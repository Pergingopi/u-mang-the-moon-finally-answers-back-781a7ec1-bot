"""Publish the Moon's one-line comeback to entry.txt.

The entry is a single line in the Moon's voice, answering four
billion years of wishes, howls and late-night promises. It is checked
against the sealed gate (UTF-8, 1-240 characters, one line, nothing
invisible) and written atomically, so the output directory may be a
bind mount and a crashed run can never leave a half-written file
behind. README.md records the losing alternatives and why they lost.
"""

import os
import stat
import sys
import unicodedata
from contextlib import suppress

# The comeback itself. One line, plain visible text.
ENTRY = "Four billion years of pulling tides, and your biggest wish is 'make him text back'? I move oceans, Brenda. I don't do read receipts."

LIMIT_CHARS = 240
OUTPUT_NAME = "entry.txt"
STAGING_PREFIX = ".entry-"
STAGING_SUFFIX = ".tmp"
BREAK_CHARS = "\n\r\u2028\u2029"

# Code points refused no matter what their category claims.
NONCHARACTERS = frozenset(range(0xFDD0, 0xFDF0)) | {0xFFFE, 0xFFFF}
C1_RANGE = range(0x0080, 0x00A0)
SURROGATE_RANGE = range(0xD800, 0xE000)


def _rule_break(ch):
    """Refuse line breaks, the one thing a one-line entry cannot hold."""
    if ch in BREAK_CHARS:
        return "line break"
    return None


def _rule_bom(ch):
    """Refuse the byte order mark, invisible at the start of a file."""
    if ord(ch) == 0xFEFF:
        return "byte order mark (U+FEFF)"
    return None


def _rule_noncharacter(ch):
    """Refuse Unicode noncharacters, which carry no text at all."""
    code = ord(ch)
    if code in NONCHARACTERS:
        return "Unicode noncharacter U+%04X" % code
    return None


def _rule_surrogate(ch):
    """Refuse lone surrogates, which cannot encode to UTF-8."""
    code = ord(ch)
    if code in SURROGATE_RANGE:
        return "surrogate U+%04X" % code
    return None


def _rule_control(ch):
    """Refuse C0/C1 and other control characters."""
    code = ord(ch)
    if code in C1_RANGE or unicodedata.category(ch) == "Cc":
        return "control character U+%04X" % code
    return None


def _rule_format(ch):
    """Refuse invisible format marks (zero-width, joiners, and kin)."""
    if unicodedata.category(ch) == "Cf":
        return "invisible format character U+%04X" % ord(ch)
    return None


def _rule_space(ch):
    """Refuse Unicode spaces other than the ordinary ASCII space."""
    code = ord(ch)
    if unicodedata.category(ch) == "Zs" and code != 0x20:
        return "Unicode space U+%04X" % code
    return None


def _rule_separator(ch):
    """Refuse line and paragraph separators."""
    if unicodedata.category(ch) in ("Zl", "Zp"):
        return "line separator U+%04X" % ord(ch)
    return None


# Every character rule, in the order it is applied: the first rule
# that objects names the refusal, and nothing later runs. The order
# matches the gate's original refusals, so the first error a bad
# character reports is unchanged.
CHAR_RULES = (
    _rule_break,
    _rule_bom,
    _rule_noncharacter,
    _rule_surrogate,
    _rule_control,
    _rule_format,
    _rule_space,
    _rule_separator,
)


def _bad_char_reason(ch):
    """Name the problem with one character, or None when it is fine."""
    for rule in CHAR_RULES:
        reason = rule(ch)
        if reason is not None:
            return reason
    return None


def _shape_not_string(text):
    if not isinstance(text, str):
        return "entry must be a string"
    return None


def _shape_empty(text):
    if not text:
        return "entry is empty"
    return None


def _shape_whitespace_only(text):
    if not text.strip():
        return "entry is only whitespace"
    return None


def _shape_too_long(text):
    if len(text) > LIMIT_CHARS:
        return "entry is over the %d limit" % LIMIT_CHARS
    return None


def _shape_padded(text):
    if text != text.strip():
        return "entry has leading or trailing whitespace"
    return None


def _shape_broken_line(text):
    if any(ch in BREAK_CHARS for ch in text):
        return "entry contains a line break"
    return None


# Every shape check, in gate order: the first failure names the
# problem and nothing later runs.
SHAPE_CHECKS = (
    _shape_not_string,
    _shape_empty,
    _shape_whitespace_only,
    _shape_too_long,
    _shape_padded,
    _shape_broken_line,
)


def validate_entry(text):
    """Run every gate check; hand the text back unchanged when it passes.

    The whole entry is rejected, never repaired: the first bad shape
    or the first bad character found names the refusal.
    """
    for check in SHAPE_CHECKS:
        problem = check(text)
        if problem is not None:
            raise ValueError(problem)
    for ch in text:
        reason = _bad_char_reason(ch)
        if reason is not None:
            raise ValueError("entry contains a forbidden character: %s" % reason)
    return text


def _output_dir_from_env():
    """Turn MAKEFUN_OUTPUT_DIR (default /output) into an absolute path."""
    raw = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    if not raw:
        raise ValueError("MAKEFUN_OUTPUT_DIR is empty")
    if "\x00" in raw:
        raise ValueError("MAKEFUN_OUTPUT_DIR contains a NUL byte")
    return os.path.abspath(raw.strip())


def prepare_output_directory():
    """Resolve the output directory and make sure it is usable.

    The directory is created when missing and must be a real,
    writable directory. Nothing inside it is touched here; clearing
    happens in the next step, once the entry itself has validated.
    """
    path = _output_dir_from_env()
    if os.path.lexists(path) and not os.path.isdir(path):
        raise ValueError("output path %r is not a directory" % path)
    os.makedirs(path, exist_ok=True)
    if not os.access(path, os.W_OK):
        raise ValueError("output directory %r is not writable" % path)
    return path


def _drop_file(path):
    """Unlink one file or symlink; ignore it when already gone."""
    with suppress(FileNotFoundError, OSError):
        os.unlink(path)


def clear_output_contents(path):
    """Empty the output directory's contents, never the directory.

    Plain files and symlinks go; subdirectories are left alone. This
    runs before publishing so a stale entry.txt or staging file from
    an earlier run can never be mistaken for this run's output.
    """
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_symlink() or entry.is_file(follow_symlinks=False):
                _drop_file(entry.path)


def _flush_directory(directory):
    """Fsync the directory so a rename inside it is durable."""
    try:
        with os.fdopen(os.open(directory, os.O_RDONLY)) as handle:
            os.fsync(handle.fileno())
    except OSError:
        pass


def _staging_path(directory):
    """Name this run's staging file inside the output directory.

    The name carries the process id, so two runs staging at once
    never collide, and a stale file with the same name is discarded
    before the exclusive create.
    """
    tmp_name = "%s%d%s" % (STAGING_PREFIX, os.getpid(), STAGING_SUFFIX)
    return os.path.join(directory, tmp_name)


def _stage_payload(directory, payload):
    """Write the payload to a fresh staging file and flush it to disk.

    The staging file lives inside the output directory, so the later
    rename never crosses a filesystem (a bind mount is safe). The
    file is forced to mode 0644 whatever the umask was.
    """
    tmp_path = _staging_path(directory)
    _drop_file(tmp_path)
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with os.fdopen(fd, "wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(tmp_path, 0o644)
    return tmp_path


def _commit_staged(tmp_path, directory):
    """Move the staged file over entry.txt and make the rename durable."""
    final_path = os.path.join(directory, OUTPUT_NAME)
    os.replace(tmp_path, final_path)
    _flush_directory(directory)
    return final_path


def atomic_write(directory, payload):
    """Publish payload bytes as entry.txt inside directory, atomically.

    A failed rename cleans up the staging file and the error
    propagates; nothing half-written is ever left behind.
    """
    tmp_path = _stage_payload(directory, payload)
    try:
        return _commit_staged(tmp_path, directory)
    except BaseException:
        _drop_file(tmp_path)
        raise


def _verify_published(path, payload):
    """Read the published file back and confirm bytes, text and mode."""
    with open(path, "rb") as handle:
        data = handle.read()
    if data != payload:
        raise ValueError("published file differs from the payload")
    text = data.decode("utf-8")
    validate_entry(text.rstrip("\n"))
    if stat.S_IMODE(os.stat(path).st_mode) != 0o644:
        raise ValueError("published file mode is not 0644")
    return text


def publish_entry(payload):
    """Run the whole publish pipeline for one validated payload.

    The output directory is resolved and emptied first, then the
    payload is written atomically and read back for verification.
    The directory itself is never removed, only its contents.
    """
    directory = prepare_output_directory()
    clear_output_contents(directory)
    return _verify_published(atomic_write(directory, payload), payload)


def _entry_payload():
    """Encode the validated entry as UTF-8 bytes with one newline."""
    return (validate_entry(ENTRY) + "\n").encode("utf-8")


def main(argv=None):
    """Validate the entry, publish it atomically, and verify the result."""
    try:
        publish_entry(_entry_payload())
    except (ValueError, OSError, UnicodeError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
