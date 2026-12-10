# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 hutchx86
"""Read and update aiport.env without disturbing the rest of the file.

systemd's EnvironmentFile, the macOS wrapper and Docker's env_file parse this file
differently. Values are therefore written plain, unquoted, and validated to exclude
anything the parsers disagree about: #, quotes, backslashes and control characters.
Comments, blank lines and unknown keys stay where they are.

The shape is deliberately the same as diy-key's stage7_webui/envfile.py so the two
can be extracted into one module later.
"""
import os
import re
import shutil
import time

import catalog

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")
_HEADER = ("# DIY-Port settings. The local web UI edits this file; keys it does not know "
           "are kept.\n")


class EnvError(Exception):
    pass


def _strip_quotes(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def parse(text):
    """(values, lines). Last assignment wins, as in every target's parser."""
    values = {}
    lines = text.splitlines(keepends=True)
    for line in lines:
        match = _LINE.match(line.rstrip("\r\n"))
        if match:
            values[match.group(1)] = _strip_quotes(match.group(2))
    return values, lines


def read(path):
    """(values, error). A missing file is empty, not an error."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            values, _ = parse(f.read())
        return values, ""
    except FileNotFoundError:
        return {}, ""
    except OSError as e:
        return {}, f"cannot read {path}: {e}"


def _backup(path):
    """One timestamped copy before each edit; keep the newest five (0600)."""
    try:
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        target = f"{path}.bak-{stamp}"
        shutil.copy2(path, target)
        os.chmod(target, 0o600)
        directory = os.path.dirname(path) or "."
        backups = sorted(name for name in os.listdir(directory)
                         if name.startswith(os.path.basename(path) + ".bak-"))
        for name in backups[:-5]:
            try:
                os.remove(os.path.join(directory, name))
            except OSError:
                pass
        return target
    except OSError:
        return ""


def _atomic_write(path, text):
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    try:
        original = os.stat(path)
        owner = (original.st_uid, original.st_gid)
    except OSError:
        owner = None
        # A new file written by the root launchd daemon should stay editable by the
        # account that installed it.
        try:
            owner = (int(os.environ.get("SUDO_UID", "")),
                     int(os.environ.get("SUDO_GID", "")))
        except (TypeError, ValueError):
            owner = None
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if owner is not None:
            try:
                os.chown(tmp, *owner)
            except OSError:
                pass
        try:
            os.replace(tmp, path)
        except OSError:
            # A single-file bind mount (Docker's /config/aiport.env) cannot be
            # replaced; rewrite the existing inode. The backup above covers a
            # crash during the non-atomic window.
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        try:
            dfd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass
    finally:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass


IDENTITY_KEYS = {
    "AIPORT_SYSID",
    "AIPORT_PLATFORM",
    "AIPORT_DISCOVERY_PLATFORM",
    "AIPORT_FW_VERSION",
    "AIPORT_DISCOVERY_FW_VERSION",
}


def write(path, updates, allowed=None):
    """Apply {key: value} to path. Returns (changed keys, backup path).

    Raises EnvError for an unknown key or an invalid value. A value of None or an
    empty string clears the key (the line is removed when it exists).
    """
    if not isinstance(updates, dict):
        raise EnvError("settings must be an object")
    allowed = set(catalog.SETTINGS) if allowed is None else set(allowed)
    normalized = {}
    for key, value in updates.items():
        if key not in allowed:
            raise EnvError(f"unknown setting {key}")
        clean, error = catalog.validate(key, value)
        if error:
            raise EnvError(error)
        normalized[key] = clean
    return _apply(path, normalized)


def write_identity(path, values):
    """Write fixed model identity keys.

    These are not operator settings, so they bypass the catalog. The caller
    supplies only known keys with literal single-line values.
    """
    if not isinstance(values, dict):
        raise EnvError("identity must be an object")
    normalized = {}
    for key, value in values.items():
        if key not in IDENTITY_KEYS:
            raise EnvError(f"unknown identity key {key}")
        text = str(value).strip()
        if not text or any(ord(c) < 32 for c in text):
            raise EnvError(f"{key} must be a non-empty single line")
        normalized[key] = text
    return _apply(path, normalized)


def _apply(path, normalized):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except FileNotFoundError:
        text = _HEADER
    except OSError as e:
        raise EnvError(f"cannot read {path}: {e}") from e

    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith(("\n", "\r")):
        lines[-1] += "\n"
    changed = []
    missing = []
    for key, value in normalized.items():
        prefix = re.compile(r"^\s*(?:export\s+)?" + re.escape(key) + r"\s*=")
        hits = [index for index, line in enumerate(lines) if prefix.match(line)]
        if value == "":
            if hits:
                for index in reversed(hits):
                    lines.pop(index)
                changed.append(key)
            # clearing an absent key is a no-op, not a change
            continue
        if hits:
            lines[hits[0]] = f"{key}={value}\n"
            for index in reversed(hits[1:]):
                lines.pop(index)
            changed.append(key)
        else:
            missing.append((key, f"{key}={value}\n"))
    if missing:
        if lines and lines[-1].strip():
            lines.append("\n")
        lines.append("# Set by diy-port\n")
        for key, line in missing:
            lines.append(line)
            changed.append(key)
    if not changed:
        return [], ""
    backup = _backup(path) if os.path.exists(path) else ""
    _atomic_write(path, "".join(lines))
    return changed, backup


def public_values(path, environ=None):
    """Effective values for the UI: the file wins for display, the environment fills
    keys the file does not set. Secrets are reported as set/not set, never echoed."""
    environ = os.environ if environ is None else environ
    file_values, error = read(path)
    values = {}
    for key, spec in catalog.SETTINGS.items():
        from_file = key in file_values
        raw = file_values.get(key)
        if raw is None:
            raw = environ.get(key, "")
        values[key] = {
            "value": "" if spec["secret"] else (raw or ""),
            "set": bool(str(raw or "").strip()),
            "from_file": from_file,
            "from_env": (not from_file) and key in environ,
            "secret": spec["secret"],
        }
    return values, error
