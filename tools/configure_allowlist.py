#!/usr/bin/env python3
"""Safely list or update the hardened install's root-owned read allowlist."""

from __future__ import annotations

import argparse
import os
import pwd
import re
import stat
import subprocess
import sys
from pathlib import Path


PRODUCT_ROOT = Path("/Library/Application Support/ChatGPTCodexIMessage")
HEADER = "# Root-owned read allowlist. Managed by configure_allowlist.py.\n"
PHONE_RE = re.compile(r"^[ (]*(?:\+[ (]*)?[0-9][0-9().\- ]*$")
EMAIL_ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
EMAIL_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
EMAIL_RE = re.compile(
    rf"^{EMAIL_ATOM}(?:\.{EMAIL_ATOM})*@{EMAIL_LABEL}(?:\.{EMAIL_LABEL})+$"
)
CHAT_RE = re.compile(r"^chat[A-Za-z0-9;_+.-]+$")


def allowlist_path() -> Path:
    return PRODUCT_ROOT / "users" / str(os.getuid()) / "config" / "allowed_chats.txt"


# Entry rules live in one source string: the CLI executes it here and the
# root-side writer runs the identical text, without re-reading this file.
ENTRY_RULES = r'''
def validate_entry(value: str) -> str:
    entry = value.strip()
    if not entry or len(entry) > 200 or any(ord(char) < 32 for char in entry):
        raise ValueError("entry must be 1..200 characters with no control characters")
    if PHONE_RE.fullmatch(entry):
        if _phone_has_country(entry):
            return entry
        raise ValueError(
            "phone numbers outside the US/Canada need a country code, e.g. +44 7700 900123"
        )
    if EMAIL_RE.fullmatch(entry) or CHAT_RE.fullmatch(entry):
        return entry
    raise ValueError("entry must be a phone number, email address, or chat identifier")


def _phone_has_country(entry: str) -> bool:
    """Mirror helper._phone_e164: +CC/00CC, or an unambiguous bare NANP number."""
    digits = re.sub(r"[^0-9]", "", entry)
    if entry.lstrip("( ").startswith("+"):
        return len(digits) >= 7
    if digits.startswith("00"):
        return len(digits) - 2 >= 7
    if len(digits) == 10:
        return digits[0] in "23456789" and digits[3] in "23456789"
    return (
        len(digits) == 11
        and digits[0] == "1"
        and digits[1] in "23456789"
        and digits[4] in "23456789"
    )
'''
exec(compile(ENTRY_RULES, f"{__file__}:ENTRY_RULES", "exec"))


def read_entries(path: Path) -> list[str]:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        raise RuntimeError(f"hardened allowlist missing: {path}")
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid != 0
        or metadata.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
    ):
        raise RuntimeError(f"hardened allowlist missing or invalid: {path}")
    return sorted(
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    )


# Root-side writer: re-validates the content it reads from stdin with the same
# validate_entry logic, then writes a temp file inside the root-owned config
# directory and renames it into place, so no user-writable path reaches root.
_ROOT_WRITER_MAIN = r"""
data = sys.stdin.buffer.read()
for line in data.decode("utf-8").splitlines():
    if line.strip() and not line.lstrip().startswith("#"):
        try:
            validate_entry(line)
        except ValueError as exc:
            sys.exit("rejected allowlist entry %r: %s" % (line.strip(), exc))
config_dir, name = sys.argv[4], sys.argv[5]
try:
    if not config_dir.startswith("/"):
        raise OSError("not absolute")
    dfd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    for part in filter(None, config_dir.split("/")):
        fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dfd)
        os.close(dfd)
        dfd = fd
    st = os.fstat(dfd)
    if st.st_uid != 0 or st.st_mode & 0o022:
        raise OSError("ownership")
except OSError as exc:
    sys.exit("config directory must be a root-owned, non-writable real path (%s)" % exc)
tmp = ".%s.%d.tmp" % (name, os.getpid())
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
try:
    with os.fdopen(fd, "wb") as handle:
        os.fchown(handle.fileno(), 0, 0)
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.rename(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
except BaseException:
    os.unlink(tmp, dir_fd=dfd)
    raise
"""
ROOT_WRITER = "\n".join([
    "import os, re, sys",
    "PHONE_RE, EMAIL_RE, CHAT_RE = (re.compile(p) for p in sys.argv[1:4])",
    ENTRY_RULES,
    _ROOT_WRITER_MAIN,
])


def _is_root_trusted(path: str) -> bool:
    """True when the path and every parent is a root-owned, non-symlink, not group/world writable."""
    current = Path(path)
    if not current.is_absolute():
        return False
    for part in (current, *current.parents):
        try:
            metadata = part.lstat()
        except OSError:
            return False
        if stat.S_ISLNK(metadata.st_mode) or metadata.st_uid != 0 or metadata.st_mode & 0o022:
            return False
    return True


def root_python() -> str:
    for candidate in (sys.executable, "/usr/bin/python3"):
        if candidate and _is_root_trusted(candidate):
            return candidate
    raise RuntimeError("no root-owned Python interpreter available for the root-side writer")


def install_entries(path: Path, entries: list[str]) -> None:
    if path != allowlist_path():
        raise RuntimeError("refusing an unexpected policy destination")
    kept = []
    for entry in sorted(set(entries), key=str.casefold):
        try:
            kept.append(validate_entry(entry))
        except ValueError:
            print(f"dropping entry that no longer validates: {entry}", file=sys.stderr)
    content = HEADER + "".join(f"{e}\n" for e in kept)
    patterns = [PHONE_RE.pattern, EMAIL_RE.pattern, CHAT_RE.pattern]
    subprocess.run(
        ["/usr/bin/sudo", root_python(), "-I", "-c", ROOT_WRITER, *patterns,
         str(path.parent), path.name],
        input=content.encode("utf-8"),
        check=True,
    )
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0:
        raise RuntimeError("installed allowlist is not a root-owned regular file")
    subprocess.run(["/usr/bin/sudo", "/bin/chmod", "-N", str(path)], check=True)
    subprocess.run(
        [
            "/usr/bin/sudo",
            "/bin/chmod",
            "+a",
            f"user:{pwd.getpwuid(os.getuid()).pw_name} allow read",
            str(path),
        ],
        check=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("add", "remove", "list"))
    parser.add_argument("entry", nargs="?")
    args = parser.parse_args()
    path = allowlist_path()
    entries = read_entries(path)

    if args.action == "list":
        if args.entry is not None:
            parser.error("list does not accept an entry")
        print("\n".join(entries))
        return 0
    if args.entry is None:
        parser.error(f"{args.action} requires an entry")

    # Remove matches stored text as-is so entries that no longer validate can be removed.
    entry = validate_entry(args.entry) if args.action == "add" else args.entry.strip()
    if args.action == "add":
        entries.append(entry)
    else:
        entries = [existing for existing in entries if existing.casefold() != entry.casefold()]
    install_entries(path, entries)
    print(f"{args.action} complete: {entry}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
