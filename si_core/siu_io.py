# -*- coding: utf-8 -*-
r"""
Zentraler Steuerungs-, Konfigurations- und Sicherheitsbaustein fuer SokoIur (si_core).
Verwaltet das Lesen und atomare Schreiben von *.siu-Dateien (lokal.siu, netz.siu,
Adressen.siu, datenstand.siu) in cp1252, stellt gemeinsame Aktenzeichen-,
Rubrum-, Versions- und Datum-/Seriendatum-Helfer (Basis 1899-12-30) sowie
getbundelte Ressourcen-/Werkzeug-Helfer bereit und kapselt den Zugriff auf den
Windows Credential Manager sowie Passwort-Hashing/-Verschluesselung.
"""
from __future__ import annotations

import base64
import configparser
import ctypes
import ctypes.wintypes
import hashlib
import hmac
import io
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

OLE_EPOCH = datetime(1899, 12, 30)


def _is_windows_fast() -> bool:
    if os.name == "nt":
        return True
    if sys.platform.startswith("win"):
        return True
    if "WINDIR" in os.environ or "SystemRoot" in os.environ:
        return True
    return False


def get_special_folder_26() -> Path:
    if not _is_windows_fast():
        return Path.home() / ".config"
    try:
        buf = ctypes.create_unicode_buffer(ctypes.wintypes.MAX_PATH)
        res = ctypes.windll.shell32.SHGetFolderPathW(None, 26, None, 0, buf)
        if res == 0 and buf.value:
            return Path(buf.value)
    except Exception:
        pass
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata)
    return Path.home() / "AppData" / "Roaming"


def detect_and_decode(raw_bytes: bytes) -> tuple[str, str]:
    for enc in ("cp1252", "utf-8-sig", "latin-1"):
        try:
            return raw_bytes.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("cp1252", errors="replace"), "cp1252"


def atomic_write_bytes(target_path: Path, data: bytes) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=".siu", dir=str(target_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def write_text_cp1252(file_path: Path, text: str) -> None:
    atomic_write_bytes(file_path, text.encode("cp1252", errors="replace"))


def read_ini_safe(ini_path: Path) -> configparser.ConfigParser:
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    if not ini_path.exists():
        return cp
    text, _ = detect_and_decode(ini_path.read_bytes())
    try:
        cp.read_string(text, source=str(ini_path))
    except configparser.ParsingError:
        clean_lines = []
        has_section = False
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith((";", "#")):
                clean_lines.append(line)
            elif s.startswith("[") and s.endswith("]"):
                has_section = True
                clean_lines.append(line)
            elif "=" in line and has_section:
                clean_lines.append(line)
        cp.read_string("\n".join(clean_lines), source=str(ini_path))
    return cp


def _format_ini_without_eq_spaces(raw_ini_text: str) -> str:
    out_lines: list[str] = []
    in_section = False
    for line in raw_ini_text.splitlines():
        stripped = line.lstrip()
        if not stripped or stripped.startswith((";", "#")):
            out_lines.append(line)
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            in_section = True
            out_lines.append(line)
            continue
        if in_section and "=" in line:
            key_part, val_part = line.split("=", 1)
            out_lines.append(f"{key_part.rstrip()}={val_part.lstrip()}")
        else:
            out_lines.append(line)
    trailing = "\n" if raw_ini_text.endswith("\n") else ""
    return "\n".join(out_lines) + trailing


def write_ini_cp1252(ini_path: Path, cp: configparser.ConfigParser) -> None:
    buf = io.StringIO()
    cp.write(buf)
    cleaned_text = _format_ini_without_eq_spaces(buf.getvalue())
    write_text_cp1252(ini_path, cleaned_text)


def get_ini_ci(cp: configparser.ConfigParser, section: str, option: str, fallback: str = "") -> str:
    for sec in cp.sections():
        if sec.lower() == section.lower():
            for k, v in cp.items(sec):
                if k.lower() == option.lower():
                    return str(v).strip()
    return fallback


def get_int_flexible(cp: configparser.ConfigParser, section: str, option: str, fallback: int) -> int:
    raw = get_ini_ci(cp, section, option, "")
    if not raw:
        return fallback
    cleaned = raw.replace(",", ".").strip()
    try:
        return int(round(float(cleaned)))
    except ValueError:
        return fallback


def cx_jetzt_timestamp() -> str:
    now = datetime.now()
    ticks = now.microsecond * 10
    return f"{now.strftime('%d.%m.%Y %H:%M:%S')}.{ticks:07d}"


def cx_datum_zeit() -> str:
    now = datetime.now()
    return f"{now.strftime('%d.%m.%Y')};{now.strftime('%H:%M:%S')}"


def get_bundled_resource(relative_path: str, extra_dirs: list[Path] | None = None) -> Path | None:
    rel = Path(relative_path)
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.extend([Path(meipass) / rel, Path(meipass) / rel.name])
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        for base in (exe_dir, exe_dir / "_internal"):
            candidates.extend([base / rel, base / rel.name])
    script_dir = Path(__file__).resolve().parent
    candidates.extend([script_dir / rel, script_dir / rel.name])
    if extra_dirs:
        for d in extra_dirs:
            candidates.extend([d / rel, d / rel.name])
    for cand in candidates:
        if cand.exists() and cand.is_file():
            return cand
    return None


class WinCredentialStore:
    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_SESSION = 1
    CRED_PERSIST_LOCAL_MACHINE = 2
    CRED_PERSIST_ENTERPRISE = 3

    @classmethod
    def _build_cred_struct(cls):
        class CREDENTIALW(ctypes.Structure):
            _fields_ = [
                ("Flags", ctypes.wintypes.DWORD),
                ("Type", ctypes.wintypes.DWORD),
                ("TargetName", ctypes.wintypes.LPWSTR),
                ("Comment", ctypes.wintypes.LPWSTR),
                ("LastWritten", ctypes.wintypes.FILETIME),
                ("CredentialBlobSize", ctypes.wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
                ("Persist", ctypes.wintypes.DWORD),
                ("AttributeCount", ctypes.wintypes.DWORD),
                ("Attributes", ctypes.c_void_p),
                ("TargetAlias", ctypes.wintypes.LPWSTR),
                ("UserName", ctypes.wintypes.LPWSTR),
            ]

        return CREDENTIALW

    @classmethod
    def write_secret(cls, target_name: str, username: str, secret: str) -> bool:
        if not _is_windows_fast() or not target_name or not secret:
            return False
        try:
            advapi32 = ctypes.WinDLL("advapi32.dll", use_last_error=True)
            credential_w = cls._build_cred_struct()
            blob_bytes = secret.encode("utf-16-le")
            blob_buf = (ctypes.c_byte * len(blob_bytes)).from_buffer_copy(blob_bytes)

            advapi32.CredWriteW.argtypes = [ctypes.POINTER(credential_w), ctypes.wintypes.DWORD]
            advapi32.CredWriteW.restype = ctypes.wintypes.BOOL

            for persist_mode in (
                cls.CRED_PERSIST_ENTERPRISE,
                cls.CRED_PERSIST_LOCAL_MACHINE,
                cls.CRED_PERSIST_SESSION,
            ):
                cred = credential_w()
                cred.Flags = 0
                cred.Type = cls.CRED_TYPE_GENERIC
                cred.TargetName = target_name
                cred.Comment = "SokoIur si_konfig Nextcloud App-Passwort"
                cred.CredentialBlobSize = len(blob_bytes)
                cred.CredentialBlob = ctypes.cast(blob_buf, ctypes.POINTER(ctypes.c_byte))
                cred.Persist = persist_mode
                cred.AttributeCount = 0
                cred.Attributes = None
                cred.TargetAlias = None
                cred.UserName = username or "nextcloud"

                if bool(advapi32.CredWriteW(ctypes.byref(cred), 0)):
                    return True
            return False
        except Exception:
            return False

    @classmethod
    def _read_secret_direct(cls, target_name: str) -> str:
        if not _is_windows_fast() or not target_name:
            return ""
        try:
            advapi32 = ctypes.WinDLL("advapi32.dll", use_last_error=True)
            credential_w = cls._build_cred_struct()
            pcred = ctypes.POINTER(credential_w)()
            advapi32.CredReadW.argtypes = [
                ctypes.wintypes.LPCWSTR,
                ctypes.wintypes.DWORD,
                ctypes.wintypes.DWORD,
                ctypes.POINTER(ctypes.POINTER(credential_w)),
            ]
            advapi32.CredReadW.restype = ctypes.wintypes.BOOL
            advapi32.CredFree.argtypes = [ctypes.c_void_p]

            if not advapi32.CredReadW(target_name, cls.CRED_TYPE_GENERIC, 0, ctypes.byref(pcred)):
                return ""
            try:
                size = pcred.contents.CredentialBlobSize
                if size <= 0 or not pcred.contents.CredentialBlob:
                    return ""
                raw = ctypes.string_at(pcred.contents.CredentialBlob, size)
                return raw.decode("utf-16-le", errors="ignore")
            finally:
                advapi32.CredFree(pcred)
        except Exception:
            return ""

    @classmethod
    def read_secret(cls, target_name: str, timeout_sek: float = 1.5) -> str:
        if not _is_windows_fast() or not target_name:
            return ""
        try:
            return cls._read_secret_direct(target_name) or ""
        except Exception:
            return ""


class ProgramPasswordCrypto:
    ITERATIONS = 200_000

    @classmethod
    def hash_program_password(cls, password: str, salt_b64: str = "") -> tuple[str, str]:
        salt = base64.b64decode(salt_b64) if salt_b64 else os.urandom(16)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, cls.ITERATIONS)
        return base64.b64encode(salt).decode("ascii"), base64.b64encode(dk).decode("ascii")

    @classmethod
    def verify_program_password(cls, password: str, salt_b64: str, expected_hash_b64: str) -> bool:
        if not salt_b64 or not expected_hash_b64:
            return True
        _, actual = cls.hash_program_password(password, salt_b64)
        return hmac.compare_digest(actual, expected_hash_b64)

    @classmethod
    def _keystream(cls, key: bytes, nonce: bytes, length: int) -> bytes:
        out = bytearray()
        counter = 0
        while len(out) < length:
            block = hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
            out.extend(block)
            counter += 1
        return bytes(out[:length])

    @classmethod
    def encrypt_with_program_password(cls, plaintext: str, program_password: str) -> str:
        salt = os.urandom(16)
        nonce = os.urandom(16)
        master = hashlib.pbkdf2_hmac("sha256", program_password.encode("utf-8"), salt, cls.ITERATIONS)
        enc_key = hashlib.sha256(master + b"enc").digest()
        mac_key = hashlib.sha256(master + b"mac").digest()
        pt_bytes = plaintext.encode("utf-8")
        ks = cls._keystream(enc_key, nonce, len(pt_bytes))
        ct = bytes(a ^ b for a, b in zip(pt_bytes, ks))
        tag = hmac.new(mac_key, salt + nonce + ct, hashlib.sha256).digest()
        payload = base64.b64encode(salt + nonce + tag + ct).decode("ascii")
        return f"ENC_PW:{payload}"


def format_bytes(num_bytes: int | float) -> str:
    val = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0:
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.1f} TB"


def find_pg_tool(tool_name: str) -> str | None:
    found = shutil.which(tool_name)
    if found:
        return found
    if platform.system() == "Windows":
        exe_name = f"{tool_name}.exe" if not tool_name.lower().endswith(".exe") else tool_name
        for base in (Path("C:/Program Files/PostgreSQL"), Path("C:/Program Files (x86)/PostgreSQL")):
            if base.exists():
                for ver_dir in sorted(base.iterdir(), reverse=True):
                    cand = ver_dir / "bin" / exe_name
                    if cand.exists():
                        return str(cand)
        pgadmin_base = Path("C:/Program Files/pgAdmin 4")
        if pgadmin_base.exists():
            for cand in sorted(pgadmin_base.rglob(exe_name), reverse=True):
                if cand.exists():
                    return str(cand)
    return None


def _expand_two_digit_year(yy: int) -> int:
    return 2000 + yy if yy <= 79 else 1900 + yy


def _dt_to_serial_str(dt: datetime) -> str:
    delta = dt - OLE_EPOCH
    serial = delta.days + (delta.seconds + delta.microseconds / 1_000_000.0) / 86400.0
    return f"{serial:.6f}".rstrip("0").rstrip(".").replace(".", ",")


def parse_verjaehrung_datum(raw_val: object) -> datetime | None:
    """Parst Verjaehrungseingaben flexibel (ddmmyy, ddmmyyyy, dd.mm.yy, dd.mm.yyyy,
    dd,mm,yy, dd,mm,yyyy, yyyy-mm-dd sowie 2- oder 4-stellige Jahreszahlen).
    """
    if raw_val is None:
        return None
    if isinstance(raw_val, datetime):
        return raw_val
    if isinstance(raw_val, date):
        return datetime(raw_val.year, raw_val.month, raw_val.day)

    raw = str(raw_val).strip()
    if not raw:
        return None

    m_compact = re.fullmatch(r"(\d{2})(\d{2})(\d{2}|\d{4})", raw)
    if m_compact:
        day_i = int(m_compact.group(1))
        mon_i = int(m_compact.group(2))
        yr_raw = m_compact.group(3)
        yr_i = _expand_two_digit_year(int(yr_raw)) if len(yr_raw) == 2 else int(yr_raw)
        try:
            return datetime(yr_i, mon_i, day_i)
        except ValueError:
            return None

    m_sep = re.fullmatch(r"(\d{1,2})[.,](\d{1,2})[.,](\d{2}|\d{4})", raw)
    if m_sep:
        day_i = int(m_sep.group(1))
        mon_i = int(m_sep.group(2))
        yr_raw = m_sep.group(3)
        yr_i = _expand_two_digit_year(int(yr_raw)) if len(yr_raw) == 2 else int(yr_raw)
        try:
            return datetime(yr_i, mon_i, day_i)
        except ValueError:
            return None

    try:
        return datetime.strptime(raw, "%Y-%m-%d")
    except ValueError:
        pass

    if raw.isdigit():
        if len(raw) == 4:
            try:
                return datetime(int(raw), 12, 31)
            except ValueError:
                return None
        if len(raw) == 2:
            yr_i = _expand_two_digit_year(int(raw))
            try:
                return datetime(yr_i, 12, 31)
            except ValueError:
                return None

    return None


def parse_cx_serial_datum(raw_val: object) -> tuple[datetime | None, str]:
    if raw_val is None:
        return None, ""
    if isinstance(raw_val, datetime):
        return raw_val, _dt_to_serial_str(raw_val)
    if isinstance(raw_val, date):
        dt = datetime(raw_val.year, raw_val.month, raw_val.day)
        return dt, str((dt - OLE_EPOCH).days)
    if isinstance(raw_val, (int, float, Decimal)):
        fval = float(raw_val)
        if fval <= 0:
            return None, ""
        dt = OLE_EPOCH + timedelta(days=fval)
        return dt, f"{fval:.6f}".rstrip("0").rstrip(".").replace(".", ",")

    txt = str(raw_val).strip()
    if not txt:
        return None, ""

    m_compact = re.match(
        r"^(\d{2})(\d{2})(\d{2}|\d{4})(?:[\s;]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?$",
        txt,
    )
    if m_compact:
        day_i = int(m_compact.group(1))
        mon_i = int(m_compact.group(2))
        yr_raw = m_compact.group(3)
        yr_i = _expand_two_digit_year(int(yr_raw)) if len(yr_raw) == 2 else int(yr_raw)
        hr_i = int(m_compact.group(4) or 0)
        min_i = int(m_compact.group(5) or 0)
        sec_i = int(m_compact.group(6) or 0)
        try:
            dt = datetime(yr_i, mon_i, day_i, hr_i, min_i, sec_i)
            return dt, _dt_to_serial_str(dt)
        except ValueError:
            pass

    m_sep = re.match(
        r"^(\d{1,2})[.,](\d{1,2})[.,](\d{2}|\d{4})(?:[\s;]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?$",
        txt,
    )
    if m_sep:
        day_i = int(m_sep.group(1))
        mon_i = int(m_sep.group(2))
        yr_raw = m_sep.group(3)
        yr_i = _expand_two_digit_year(int(yr_raw)) if len(yr_raw) == 2 else int(yr_raw)
        hr_i = int(m_sep.group(4) or 0)
        min_i = int(m_sep.group(5) or 0)
        sec_i = int(m_sep.group(6) or 0)
        try:
            dt = datetime(yr_i, mon_i, day_i, hr_i, min_i, sec_i)
            return dt, _dt_to_serial_str(dt)
        except ValueError:
            pass

    for fmt in (
        "%d.%m.%Y %H:%M:%S",
        "%d.%m.%Y %H:%M",
        "%d.%m.%Y",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d;%H:%M:%S",
        "%Y-%m-%d",
    ):
        try:
            dt = datetime.strptime(txt, fmt)
            return dt, _dt_to_serial_str(dt)
        except ValueError:
            pass

    num_txt = txt.replace(",", ".")
    try:
        serial_float = float(num_txt)
        if serial_float <= 0:
            return None, txt
        dt = OLE_EPOCH + timedelta(days=serial_float)
        serial_str = txt if "," in txt else txt.replace(".", ",")
        return dt, serial_str
    except ValueError:
        return None, txt


def _ermittle_standard_si_akte_dir() -> Path | None:
    kandidaten: list[Path] = []
    for env_key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        base = (os.environ.get(env_key) or "").strip()
        if base:
            kandidaten.append(Path(base) / "si_akte")
    kandidaten.append(Path(r"C:\Program Files\si_akte"))
    gesehen: set[str] = set()
    for cand in kandidaten:
        key = str(cand).lower()
        if key in gesehen:
            continue
        gesehen.add(key)
        try:
            if cand.exists() and cand.is_dir():
                return cand
        except OSError:
            continue
    return None


class SiuManager:
    """Zentrale Verwaltung der SokoIur .siu-Dateien im Zeichensatz cp1252."""

    def __init__(self) -> None:
        self.pfad_lokal: Path = get_special_folder_26() / "SokoIur"
        self.lokal_siu_path: Path = self.pfad_lokal / "lokal.siu"
        self.netz_siu_path: Path = Path("netz.siu")
        self.pfad_netz: Path = Path(".")
        self.pfad_prog: Path = Path(".")
        self.pfad_offline: Path = self.pfad_lokal / "offline_adressen.sqlite"
        self.offline_aktiv: bool = False
        self.offline_sync_ausstehend: bool = False
        self.akte_exe_modus: str = "cx"
        self.reload()

    def reload(self) -> None:
        base_dir = get_special_folder_26() / "SokoIur"
        self.pfad_lokal = base_dir
        siu_path = self.pfad_lokal / "lokal.siu"
        if not siu_path.exists() and (self.pfad_lokal / "Lokal.siu").exists():
            siu_path = self.pfad_lokal / "Lokal.siu"
        self.lokal_siu_path = siu_path

        cp = read_ini_safe(siu_path)
        lokal_override = get_ini_ci(cp, "Pfade", "lokal", "")
        if lokal_override and Path(lokal_override).suffix.lower() != ".siu":
            self.pfad_lokal = Path(lokal_override)
            cand = self.pfad_lokal / "lokal.siu"
            if cand.exists():
                self.lokal_siu_path = cand
                cp = read_ini_safe(cand)

        netz_raw = get_ini_ci(cp, "Pfade", "Netz", "")
        prog_raw = get_ini_ci(cp, "Pfade", "Prog", "")
        offline_pfad_raw = get_ini_ci(cp, "Pfade", "Offline", "")
        offline_flag_raw = get_ini_ci(cp, "Offline", "Offline", "0")
        pending_flag_raw = get_ini_ci(cp, "Offline", "SyncAusstehend", "0")

        akte_raw = get_ini_ci(cp, "Programme", "AkteExe", "").strip().lower()
        if not akte_raw:
            akte_raw = get_ini_ci(cp, "Akte", "ExeModus", "").strip().lower()
        if akte_raw in ("python", "aktes", "aktes.exe", "py"):
            self.akte_exe_modus = "python"
        else:
            self.akte_exe_modus = "cx"

        self.pfad_netz = Path(netz_raw) if netz_raw else Path(".")
        std_prog = _ermittle_standard_si_akte_dir()
        if prog_raw:
            p_prog = Path(prog_raw)
            if p_prog.exists() or std_prog is None:
                self.pfad_prog = p_prog
            else:
                self.pfad_prog = std_prog
        else:
            self.pfad_prog = std_prog if std_prog is not None else Path(".")
        self.offline_aktiv = offline_flag_raw.strip() == "1"
        self.offline_sync_ausstehend = pending_flag_raw.strip() == "1"

        if offline_pfad_raw:
            p_off = Path(offline_pfad_raw)
            self.pfad_offline = p_off / "offline_adressen.sqlite" if p_off.suffix.lower() != ".sqlite" else p_off
        else:
            self.pfad_offline = self.pfad_lokal / "offline_adressen.sqlite"
        self.netz_siu_path = self.pfad_netz / "netz.siu"

    def read_netz_config(self) -> configparser.ConfigParser:
        self.netz_siu_path = self.pfad_netz / "netz.siu"
        if self.netz_siu_path.exists():
            return read_ini_safe(self.netz_siu_path)
        return configparser.ConfigParser(strict=False, interpolation=None)

    def set_akte_exe_modus(self, modus: str) -> None:
        normalisiert = "python" if str(modus).strip().lower() in ("python", "aktes", "aktes.exe", "py") else "cx"
        target_ini = self.lokal_siu_path
        cp = read_ini_safe(target_ini)
        if not cp.has_section("Programme"):
            cp.add_section("Programme")
        cp.set("Programme", "AkteExe", "aktes.exe" if normalisiert == "python" else "akte.exe")
        self.akte_exe_modus = normalisiert
        write_ini_cp1252(target_ini, cp)

    def resolve_akte_exe_path(self, cx_fallback_name: str = "akte.exe") -> Path:
        ziel_datei = "aktes.exe" if self.akte_exe_modus == "python" else cx_fallback_name
        kandidaten_dirs = [self.pfad_prog, self.pfad_netz, self.pfad_lokal]
        std_prog = _ermittle_standard_si_akte_dir()
        if std_prog is not None and std_prog not in kandidaten_dirs:
            kandidaten_dirs.insert(1, std_prog)
        if getattr(sys, "frozen", False):
            kandidaten_dirs.insert(0, Path(sys.executable).resolve().parent)

        for basis in kandidaten_dirs:
            kandidat = basis / ziel_datei
            if kandidat.exists():
                return kandidat
        return self.pfad_prog / ziel_datei

    def set_offline_modus(self, aktiv: bool, sync_ausstehend: bool | None = None) -> None:
        target_ini = self.lokal_siu_path
        cp = read_ini_safe(target_ini)
        if not cp.has_section("Offline"):
            cp.add_section("Offline")
        cp.set("Offline", "Offline", "1" if aktiv else "0")
        if sync_ausstehend is not None:
            cp.set("Offline", "SyncAusstehend", "1" if sync_ausstehend else "0")
            self.offline_sync_ausstehend = sync_ausstehend
        self.offline_aktiv = aktiv
        write_ini_cp1252(target_ini, cp)

    def set_offline_sync_ausstehend(self, ausstehend: bool) -> None:
        target_ini = self.lokal_siu_path
        cp = read_ini_safe(target_ini)
        if not cp.has_section("Offline"):
            cp.add_section("Offline")
        cp.set("Offline", "SyncAusstehend", "1" if ausstehend else "0")
        self.offline_sync_ausstehend = ausstehend
        write_ini_cp1252(target_ini, cp)

    def aktualisiere_datenstand(self, key_name: str = "adressen.mdb", mit_ticks: bool = False) -> None:
        stand_file = self.pfad_netz / "datenstand.siu"
        cp = read_ini_safe(stand_file)
        if not cp.has_section("geschrieben"):
            cp.add_section("geschrieben")
        wert = cx_jetzt_timestamp()
        if mit_ticks:
            wert = f"{wert}{datetime.now().microsecond * 10}"
        cp.set("geschrieben", key_name, wert)
        write_ini_cp1252(stand_file, cp)

    def naechste_id_holen_und_erhoehen(self, fallback_start: int = 5) -> int:
        adr_ini = self.pfad_netz / "Adressen.siu"
        cp = read_ini_safe(adr_ini)
        current_id = get_int_flexible(cp, "ID", "nächste", fallback_start)
        if not cp.has_section("ID"):
            cp.add_section("ID")
        cp.set("ID", "nächste", str(current_id + 1))
        write_ini_cp1252(adr_ini, cp)
        return current_id


def starte_akte_programm(
    args: list[str] | None = None,
    siu: SiuManager | None = None,
    cx_fallback_name: str = "akte.exe",
) -> subprocess.Popen:
    mgr = siu if siu is not None else SiuManager()
    mgr.reload()
    exe_path = mgr.resolve_akte_exe_path(cx_fallback_name=cx_fallback_name)
    if not exe_path.exists():
        raise FileNotFoundError(f"Ausführbare Datei für Akte nicht gefunden: {exe_path}")
    cmd = [str(exe_path)] + (args if args is not None else sys.argv[1:])
    return subprocess.Popen(cmd, cwd=str(exe_path.parent))


AZ_MUSTER = re.compile(r"^\s*(\d+)\s*/\s*(\d+)\s*$")


def parse_und_normalisiere_az(az_text: str | None) -> tuple[str, str] | None:
    if not az_text:
        return None
    match = AZ_MUSTER.match(az_text.strip())
    if not match:
        return None
    return match.group(1), match.group(2)


def teile_az_in_felder(az_text: str | None) -> tuple[str, str]:
    roh = (az_text or "").strip()
    if not roh:
        return "", ""
    if "/" in roh:
        links, rechts = roh.split("/", 1)
        return re.sub(r"\D+", "", links), re.sub(r"\D+", "", rechts)
    return re.sub(r"\D+", "", roh), ""


def ermittle_siu_datei_pfad(aktengrundpfad_str: str | None, jahr: str, nr: str) -> Path | None:
    roh = (aktengrundpfad_str or "").strip()
    if not roh:
        return None
    basis = Path(roh).expanduser()
    if basis.name.lower() == "akte":
        basis = basis.parent
    return basis / "Daten" / jahr / nr / f"{jahr}_{nr}.siu"


def lese_rubrum_aus_siu(
    siu_pfad: Path | None,
    log_fn: Callable[[str], None] | None = None,
) -> str | None:
    if siu_pfad is None:
        return None
    try:
        if not siu_pfad.exists() or not siu_pfad.is_file():
            if log_fn:
                log_fn(f"Hinweis: SIU-Datei nicht gefunden: {siu_pfad}")
            return None

        cp = read_ini_safe(siu_pfad)
        wert = get_ini_ci(cp, "Rubrum", "Rubrum", "")
        if not wert:
            for sec in cp.sections():
                val = get_ini_ci(cp, sec, "Rubrum", "")
                if val:
                    wert = val
                    break

        if wert:
            if log_fn:
                log_fn(f"Rubrum aus '{siu_pfad.name}' gelesen: '{wert}'")
            return wert
        return None
    except Exception as exc:
        if log_fn:
            log_fn(f"Fehler beim Lesen von '{siu_pfad}': {exc}")
        return None


def _lese_windows_exe_file_version(exe_pfad: Path) -> str | None:
    if not _is_windows_fast() or not exe_pfad.exists() or not exe_pfad.is_file():
        return None
    try:
        version_dll = ctypes.windll.version
        pfad_str = str(exe_pfad)
        dummy = ctypes.wintypes.DWORD(0)
        size = version_dll.GetFileVersionInfoSizeW(pfad_str, ctypes.byref(dummy))
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not version_dll.GetFileVersionInfoW(pfad_str, 0, size, buf):
            return None

        lp_buffer = ctypes.c_void_p()
        pu_len = ctypes.wintypes.UINT(0)
        if not version_dll.VerQueryValueW(buf, "\\", ctypes.byref(lp_buffer), ctypes.byref(pu_len)):
            return None

        class VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_ = [
                ("dwSignature", ctypes.wintypes.DWORD),
                ("dwStrucVersion", ctypes.wintypes.DWORD),
                ("dwFileVersionMS", ctypes.wintypes.DWORD),
                ("dwFileVersionLS", ctypes.wintypes.DWORD),
                ("dwProductVersionMS", ctypes.wintypes.DWORD),
                ("dwProductVersionLS", ctypes.wintypes.DWORD),
                ("dwFileFlagsMask", ctypes.wintypes.DWORD),
                ("dwFileFlags", ctypes.wintypes.DWORD),
                ("dwFileOS", ctypes.wintypes.DWORD),
                ("dwFileType", ctypes.wintypes.DWORD),
                ("dwFileSubtype", ctypes.wintypes.DWORD),
                ("dwFileDateMS", ctypes.wintypes.DWORD),
                ("dwFileDateLS", ctypes.wintypes.DWORD),
            ]

        info = ctypes.cast(lp_buffer, ctypes.POINTER(VS_FIXEDFILEINFO)).contents
        major = (info.dwFileVersionMS >> 16) & 0xFFFF
        build = info.dwFileVersionLS & 0xFFFF
        return f"{major}.{build:06d}"
    except Exception:
        return None


def lese_akte_version(
    akte_pfad_hint: str | Path | None = None,
    siu: SiuManager | None = None,
) -> dict[str, str]:
    try:
        import version as akte_ver_mod  # type: ignore

        ver = str(getattr(akte_ver_mod, "__version__", "") or "").strip()
        datum = str(getattr(akte_ver_mod, "__date__", "") or "").strip()
        if ver:
            return {"version": ver, "date": datum}
    except Exception:
        pass

    kandidaten_dirs: list[Path] = []
    if akte_pfad_hint:
        p = Path(akte_pfad_hint).expanduser()
        kandidaten_dirs.append(p.parent if p.is_file() else p)

    mgr = siu if siu is not None else SiuManager()
    for d in (mgr.pfad_prog, mgr.pfad_netz, mgr.pfad_lokal):
        if d and str(d) != ".":
            kandidaten_dirs.append(d)

    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        kandidaten_dirs.extend([exe_dir, exe_dir.parent])

    here = Path(__file__).resolve().parent
    kandidaten_dirs.extend([here, here.parent / "Akte"])

    for basis in kandidaten_dirs:
        ver_py = basis / "version.py"
        if ver_py.exists() and ver_py.is_file():
            try:
                inhalt = ver_py.read_text(encoding="utf-8")
                m_ver = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', inhalt)
                m_dat = re.search(r'__date__\s*=\s*["\']([^"\']+)["\']', inhalt)
                if m_ver:
                    return {
                        "version": m_ver.group(1).strip(),
                        "date": m_dat.group(1).strip() if m_dat else "",
                    }
            except OSError:
                pass

    for basis in kandidaten_dirs:
        for exe_name in ("aktes.exe", "Aktes.exe"):
            exe = basis / exe_name
            if exe.exists() and exe.is_file():
                ver_str = _lese_windows_exe_file_version(exe)
                if ver_str:
                    return {"version": ver_str, "date": ""}

    return {"version": "", "date": ""}


class DpapiSecretStore:
    PREFIX = "ENC_DPAPI:"

    @classmethod
    def protect(cls, plaintext: str) -> str:
        if not plaintext:
            return ""
        if plaintext.startswith(cls.PREFIX):
            return plaintext
        if not _is_windows_fast():
            return plaintext
        try:
            crypt32 = ctypes.WinDLL("crypt32.dll", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)

            class DATA_BLOB(ctypes.Structure):
                _fields_ = [("cbData", ctypes.wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

            raw = plaintext.encode("utf-8")
            buf = (ctypes.c_byte * len(raw)).from_buffer_copy(raw)
            in_blob = DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
            out_blob = DATA_BLOB()

            crypt32.CryptProtectData.argtypes = [
                ctypes.POINTER(DATA_BLOB),
                ctypes.wintypes.LPCWSTR,
                ctypes.POINTER(DATA_BLOB),
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.wintypes.DWORD,
                ctypes.POINTER(DATA_BLOB),
            ]
            crypt32.CryptProtectData.restype = ctypes.wintypes.BOOL
            kernel32.LocalFree.argtypes = [ctypes.c_void_p]

            if not crypt32.CryptProtectData(ctypes.byref(in_blob), "SokoIur_PG", None, None, None, 0x1, ctypes.byref(out_blob)):
                return plaintext
            try:
                enc_bytes = ctypes.string_at(out_blob.pbData, out_blob.cbData)
                return cls.PREFIX + base64.b64encode(enc_bytes).decode("ascii")
            finally:
                kernel32.LocalFree(out_blob.pbData)
        except Exception:
            return plaintext

    @classmethod
    def unprotect(cls, stored_value: str) -> str:
        if not stored_value:
            return ""
        if not stored_value.startswith(cls.PREFIX):
            return stored_value
        if not _is_windows_fast():
            return ""
        try:
            crypt32 = ctypes.WinDLL("crypt32.dll", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)

            class DATA_BLOB(ctypes.Structure):
                _fields_ = [("cbData", ctypes.wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

            enc_bytes = base64.b64decode(stored_value[len(cls.PREFIX):])
            buf = (ctypes.c_byte * len(enc_bytes)).from_buffer_copy(enc_bytes)
            in_blob = DATA_BLOB(len(enc_bytes), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
            out_blob = DATA_BLOB()

            crypt32.CryptUnprotectData.argtypes = [
                ctypes.POINTER(DATA_BLOB),
                ctypes.POINTER(ctypes.wintypes.LPWSTR),
                ctypes.POINTER(DATA_BLOB),
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.wintypes.DWORD,
                ctypes.POINTER(DATA_BLOB),
            ]
            crypt32.CryptUnprotectData.restype = ctypes.wintypes.BOOL
            kernel32.LocalFree.argtypes = [ctypes.c_void_p]

            if not crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0x1, ctypes.byref(out_blob)):
                return ""
            try:
                raw = ctypes.string_at(out_blob.pbData, out_blob.cbData)
                return raw.decode("utf-8")
            finally:
                kernel32.LocalFree(out_blob.pbData)
        except Exception:
            return ""


def resolve_pg_password(raw_pw: str, cred_target: str = "") -> str:
    val = (raw_pw or "").strip()
    if val.startswith(DpapiSecretStore.PREFIX):
        try:
            dec = DpapiSecretStore.unprotect(val)
            if dec:
                return dec
        except Exception:
            pass
    if cred_target and not val:
        try:
            cred_pw = WinCredentialStore.read_secret(cred_target, timeout_sek=1.0)
            if cred_pw:
                return cred_pw
        except Exception:
            pass
    return val


def normalisiere_arbeitsplatz_liste(roh_wert: str | None) -> str:
    if not roh_wert:
        return ""
    teile = re.split(r"[;,|\r\n]+", str(roh_wert))
    bereinigt: list[str] = []
    gesehen: set[str] = set()
    for t in teile:
        eintrag = t.strip()
        if eintrag and eintrag.lower() not in gesehen:
            gesehen.add(eintrag.lower())
            bereinigt.append(eintrag)
    return ";".join(bereinigt)


def lese_spiegel_konfig_aus_ini(cp: configparser.ConfigParser) -> dict[str, object]:
    intervall_sek = max(1, get_int_flexible(cp, "AktenSpiegel", "IntervallSek", 10))
    debounce_sek = max(0, get_int_flexible(cp, "AktenSpiegel", "DebounceSek", 1))
    ping_intervall_sek = max(10, get_int_flexible(cp, "AktenSpiegel", "PingIntervallSek", 300))
    log_tage = max(1, get_int_flexible(cp, "AktenSpiegel", "LogTage", 10))
    raw_ap = ""
    for sec in cp.sections():
        if sec.lower() == "aktenspiegel":
            for k, v in cp.items(sec):
                if k.lower() in ("arbeitsplaetze", "hosts", "rechner", "pinghosts"):
                    raw_ap = str(v).strip()
                    break
    arbeitsplaetze = normalisiere_arbeitsplatz_liste(raw_ap)
    hosts_liste = [h.strip() for h in arbeitsplaetze.split(";") if h.strip()]
    return {
        "intervall_sek": intervall_sek,
        "debounce_sek": debounce_sek,
        "ping_intervall_sek": ping_intervall_sek,
        "log_tage": log_tage,
        "arbeitsplaetze": arbeitsplaetze,
        "hosts": hosts_liste,
    }


def schreibe_spiegel_konfig_in_ini(
    cp: configparser.ConfigParser,
    *,
    intervall_sek: int = 10,
    debounce_sek: int = 1,
    ping_intervall_sek: int = 300,
    log_tage: int = 10,
    arbeitsplaetze: str = "",
) -> None:
    if not cp.has_section("AktenSpiegel"):
        cp.add_section("AktenSpiegel")
    cp.set("AktenSpiegel", "IntervallSek", str(max(1, int(intervall_sek))))
    cp.set("AktenSpiegel", "DebounceSek", str(max(0, int(debounce_sek))))
    cp.set("AktenSpiegel", "PingIntervallSek", str(max(10, int(ping_intervall_sek))))
    cp.set("AktenSpiegel", "LogTage", str(max(1, int(log_tage))))
    cp.set("AktenSpiegel", "Arbeitsplaetze", normalisiere_arbeitsplatz_liste(arbeitsplaetze))


def ermittle_arbeitsplatz_schluessel(arbeitsplatz_name: str = "") -> str:
    roh = (arbeitsplatz_name or "").strip()
    if not roh:
        roh = (os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME") or platform.node() or "arbeitsplatz").strip()
    bereinigt = re.sub(r"[^A-Za-z0-9_.-]+", "_", roh).strip("_")
    return bereinigt or "arbeitsplatz"


def liste_bekannte_arbeitsplaetze(
    lokal_cp: configparser.ConfigParser | None = None,
    netz_cp: configparser.ConfigParser | None = None,
) -> list[str]:
    namen: list[str] = []
    gesehen: set[str] = set()

    def _add(raw_name: str) -> None:
        key = ermittle_arbeitsplatz_schluessel(raw_name)
        if key and key.lower() not in gesehen:
            gesehen.add(key.lower())
            namen.append(key)

    _add("")
    for cp_obj in (lokal_cp, netz_cp):
        if cp_obj is None:
            continue
        for sec in cp_obj.sections():
            if sec.lower().startswith("netzspiegel_"):
                _add(sec.split("_", 1)[1])
    return namen


def lese_sync_profil_fuer_arbeitsplatz(
    lokal_cp: configparser.ConfigParser,
    netz_cp: configparser.ConfigParser | None = None,
    arbeitsplatz_name: str = "",
    default_spiegel_ordner: Path | None = None,
) -> dict[str, object]:
    ap_key = ermittle_arbeitsplatz_schluessel(arbeitsplatz_name)
    sec_name = f"NetzSpiegel_{ap_key}"

    def _get_ap(opt: str, fb: str = "") -> str:
        v_lokal_ap = get_ini_ci(lokal_cp, sec_name, opt, "")
        if v_lokal_ap != "":
            return v_lokal_ap
        if netz_cp is not None:
            v_netz_ap = get_ini_ci(netz_cp, sec_name, opt, "")
            if v_netz_ap != "":
                return v_netz_ap
        v_lokal_gen = get_ini_ci(lokal_cp, "NetzSpiegel", opt, "")
        if v_lokal_gen != "":
            return v_lokal_gen
        if netz_cp is not None:
            v_netz_gen = get_ini_ci(netz_cp, "NetzSpiegel", opt, "")
            if v_netz_gen != "":
                return v_netz_gen
        return fb

    aktiv = _get_ap("Aktiv", "0").strip() == "1"
    fallback_dir = str(default_spiegel_ordner) if default_spiegel_ordner is not None else ""
    spiegel_ordner = _get_ap("SpiegelOrdner", fallback_dir).strip() or fallback_dir
    ffs_exe = _get_ap("FreeFileSyncExe", r"C:\Program Files\FreeFileSync\FreeFileSync.exe").strip()
    batch_datei = _get_ap("BatchDatei", "").strip()
    edition = (_get_ap("Edition", "free").strip().lower() or "free")
    if edition not in ("free", "business", "donation"):
        edition = "free"
    nur_sync_server = _get_ap("NurSynchronisationServer", "0").strip() == "1"
    global_settings_xml = _get_ap("GlobalSettingsXml", "").strip()
    auto_rueckspiegelung = _get_ap("AutoRueckspiegelung", "0").strip() == "1"
    abfrage_vor_rueckspiegelung = _get_ap("AbfrageVorRueckspiegelung", "0").strip() == "1"
    rueckspiegel_ausstehend = _get_ap("RueckspiegelungAusstehend", "0").strip() == "1"
    rueckspiegel_abgelehnt_in_phase = _get_ap("RueckspiegelAbgelehntInOnlinePhase", "0").strip() == "1"

    return {
        "arbeitsplatz": ap_key,
        "aktiv": aktiv,
        "spiegel_ordner": spiegel_ordner,
        "ffs_exe": ffs_exe,
        "batch_datei": batch_datei,
        "edition": edition,
        "nur_sync_server": nur_sync_server,
        "global_settings_xml": global_settings_xml,
        "auto_rueckspiegelung": auto_rueckspiegelung,
        "abfrage_vor_rueckspiegelung": abfrage_vor_rueckspiegelung,
        "rueckspiegel_ausstehend": rueckspiegel_ausstehend,
        "rueckspiegel_abgelehnt_in_phase": rueckspiegel_abgelehnt_in_phase,
    }


def schreibe_sync_profil_fuer_arbeitsplatz(
    lokal_cp: configparser.ConfigParser,
    netz_cp: configparser.ConfigParser | None = None,
    *,
    arbeitsplatz_name: str = "",
    aktiv: bool,
    spiegel_ordner: str,
    ffs_exe: str = "",
    batch_datei: str = "",
    edition: str = "free",
    nur_sync_server: bool = False,
    global_settings_xml: str = "",
    auto_rueckspiegelung: bool = False,
    abfrage_vor_rueckspiegelung: bool | None = None,
    rueckspiegel_ausstehend: bool | None = None,
    rueckspiegel_abgelehnt_in_phase: bool | None = None,
    auch_in_netz_siu: bool = True,
    auch_in_lokal_siu: bool = True,
) -> str:
    ap_key = ermittle_arbeitsplatz_schluessel(arbeitsplatz_name)
    sec_name = f"NetzSpiegel_{ap_key}"
    norm_ed = (edition or "free").strip().lower()
    if norm_ed not in ("free", "business", "donation"):
        norm_ed = "free"

    def _write_sec(cp_obj: configparser.ConfigParser) -> None:
        if not cp_obj.has_section(sec_name):
            cp_obj.add_section(sec_name)
        cp_obj.set(sec_name, "Aktiv", "1" if aktiv else "0")
        cp_obj.set(sec_name, "SpiegelOrdner", (spiegel_ordner or "").strip())
        cp_obj.set(sec_name, "FreeFileSyncExe", (ffs_exe or "").strip())
        cp_obj.set(sec_name, "BatchDatei", (batch_datei or "").strip())
        cp_obj.set(sec_name, "Edition", norm_ed)
        cp_obj.set(sec_name, "NurSynchronisationServer", "1" if nur_sync_server else "0")
        cp_obj.set(sec_name, "GlobalSettingsXml", (global_settings_xml or "").strip())
        cp_obj.set(sec_name, "AutoRueckspiegelung", "1" if auto_rueckspiegelung else "0")
        if abfrage_vor_rueckspiegelung is not None:
            cp_obj.set(sec_name, "AbfrageVorRueckspiegelung", "1" if abfrage_vor_rueckspiegelung else "0")
        if rueckspiegel_ausstehend is not None:
            cp_obj.set(sec_name, "RueckspiegelungAusstehend", "1" if rueckspiegel_ausstehend else "0")
        if rueckspiegel_abgelehnt_in_phase is not None:
            cp_obj.set(sec_name, "RueckspiegelAbgelehntInOnlinePhase", "1" if rueckspiegel_abgelehnt_in_phase else "0")

    if auch_in_lokal_siu:
        _write_sec(lokal_cp)
    if auch_in_netz_siu and netz_cp is not None:
        _write_sec(netz_cp)
    return ap_key


def lese_arbeitsplatz_netz_spiegel_aus_lokal_ini(
    cp: configparser.ConfigParser,
    default_spiegel_ordner: Path | None = None,
) -> dict[str, object]:
    return lese_sync_profil_fuer_arbeitsplatz(
        cp, None, arbeitsplatz_name="", default_spiegel_ordner=default_spiegel_ordner
    )


def schreibe_arbeitsplatz_netz_spiegel_in_lokal_ini(
    cp: configparser.ConfigParser,
    *,
    aktiv: bool,
    spiegel_ordner: str,
    ffs_exe: str = "",
    batch_datei: str = "",
    edition: str = "free",
    nur_sync_server: bool = False,
    global_settings_xml: str = "",
    auto_rueckspiegelung: bool = False,
    abfrage_vor_rueckspiegelung: bool | None = None,
    rueckspiegel_ausstehend: bool | None = None,
    rueckspiegel_abgelehnt_in_phase: bool | None = None,
) -> None:
    schreibe_sync_profil_fuer_arbeitsplatz(
        cp,
        None,
        arbeitsplatz_name="",
        aktiv=aktiv,
        spiegel_ordner=spiegel_ordner,
        ffs_exe=ffs_exe,
        batch_datei=batch_datei,
        edition=edition,
        nur_sync_server=nur_sync_server,
        global_settings_xml=global_settings_xml,
        auto_rueckspiegelung=auto_rueckspiegelung,
        abfrage_vor_rueckspiegelung=abfrage_vor_rueckspiegelung,
        rueckspiegel_ausstehend=rueckspiegel_ausstehend,
        rueckspiegel_abgelehnt_in_phase=rueckspiegel_abgelehnt_in_phase,
        auch_in_netz_siu=False,
        auch_in_lokal_siu=True,
    )


def starte_freefilesync_spiegelung(
    ffs_exe_str: str,
    batch_datei_str: str,
    warten: bool = False,
    global_settings_xml: str = "",
) -> tuple[bool, str]:
    exe_path = Path((ffs_exe_str or r"C:\Program Files\FreeFileSync\FreeFileSync.exe").strip())
    batch_path = Path((batch_datei_str or "").strip())
    if not batch_datei_str or not batch_path.exists():
        return False, f"FreeFileSync-Batchdatei nicht gefunden: {batch_datei_str or '(leer)'}"
    if not exe_path.exists():
        return False, f"FreeFileSync.exe nicht gefunden: {exe_path}"
    cmd = [str(exe_path), str(batch_path)]
    if (global_settings_xml or "").strip():
        cmd.append(str(Path(global_settings_xml.strip())))
    try:
        if warten:
            res = subprocess.run(cmd, check=False)
            if res.returncode in (0, 1):
                return True, f"FreeFileSync-Abgleich abgeschlossen (Exit-Code {res.returncode})."
            return False, f"FreeFileSync beendet mit Fehlercode {res.returncode}."
        subprocess.Popen(cmd, cwd=str(batch_path.parent))
        return True, f"FreeFileSync gestartet: {batch_path.name}"
    except OSError as exc:
        return False, f"Fehler beim Starten von FreeFileSync: {exc}"


def parse_ffs_batch(batch_path: str | Path) -> dict[str, object]:
    p = Path(batch_path)
    info: dict[str, object] = {
        "exists": p.exists() and p.is_file(),
        "path": str(p),
        "pairs": [],
        "left_dir": "",
        "right_dir": "",
        "variant": "",
        "handle_error": "",
        "error": "",
    }
    if not info["exists"]:
        info["error"] = f"Datei nicht gefunden: {p}"
        return info
    try:
        tree = ET.parse(p)
        root = tree.getroot()
        pairs: list[tuple[str, str]] = []
        for pair_el in root.findall(".//Pair"):
            left_txt = (pair_el.findtext("Left") or "").strip()
            right_txt = (pair_el.findtext("Right") or "").strip()
            if left_txt or right_txt:
                pairs.append((left_txt, right_txt))
        info["pairs"] = pairs
        if pairs:
            info["left_dir"], info["right_dir"] = pairs[0]
        for tag in ("Variant", "SyncVariant"):
            val = (root.findtext(f".//{tag}") or "").strip()
            if val:
                info["variant"] = val
                break
        info["handle_error"] = (root.findtext(".//BatchConfig/HandleError") or "").strip()
    except ET.ParseError as exc:
        info["error"] = f"XML-Fehler in '{p.name}': {exc}"
    except OSError as exc:
        info["error"] = f"Lesefehler bei '{p.name}': {exc}"
    return info


def _set_or_create_subelement(parent: ET.Element, tag: str, text: str) -> ET.Element:
    el = parent.find(tag)
    if el is None:
        el = ET.SubElement(parent, tag)
    el.text = text
    return el


def speichere_oder_erstelle_ffs_batch(
    batch_path: str | Path,
    *,
    left_dir: str,
    right_dir: str,
    variant: str = "twoWay",
    handle_error: str = "Ignore",
) -> tuple[bool, str]:
    target = Path(batch_path)
    if not target.suffix:
        target = target.with_suffix(".ffs_batch")
    left_clean = (left_dir or "").strip()
    right_clean = (right_dir or "").strip()
    if not left_clean or not right_clean:
        return False, "Bitte sowohl Quelle (Links) als auch Ziel (Rechts) angeben."

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.is_file():
            tree = ET.parse(target)
            root = tree.getroot()
        else:
            root = ET.Element("FreeFileSync", {"XmlType": "BATCH", "XmlFormat": "18"})
            tree = ET.ElementTree(root)

        folder_pairs = root.find("FolderPairs")
        if folder_pairs is None:
            folder_pairs = ET.SubElement(root, "FolderPairs")
        pair = folder_pairs.find("Pair")
        if pair is None:
            pair = ET.SubElement(folder_pairs, "Pair")
        _set_or_create_subelement(pair, "Left", left_clean)
        _set_or_create_subelement(pair, "Right", right_clean)

        sync_cfg = root.find("Synchronize")
        if sync_cfg is None:
            sync_cfg = ET.SubElement(root, "Synchronize")
        _set_or_create_subelement(sync_cfg, "Variant", (variant or "twoWay").strip())

        batch_cfg = root.find("BatchConfig")
        if batch_cfg is None:
            batch_cfg = ET.SubElement(root, "BatchConfig")
        _set_or_create_subelement(batch_cfg, "HandleError", (handle_error or "Ignore").strip())

        ET.indent(tree, space="    ")
        tree.write(target, encoding="utf-8", xml_declaration=True)
        return True, f"FreeFileSync-Batchdatei gespeichert: {target}"
    except Exception as exc:
        return False, f"Fehler beim Schreiben der Batchdatei '{target}': {exc}"


def lese_ffs_fehler_und_konflikte(log_pfad: str | Path) -> list[dict[str, str]]:
    p = Path(log_pfad)
    if not p.exists() or not p.is_file():
        return []
    text, _ = detect_and_decode(p.read_bytes())
    treffer: list[dict[str, str]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        low = line.lower()
        if "conflict" in low or "konflikt" in low:
            typ = "Konflikt"
        elif "error" in low or "fehler" in low or "cannot" in low or "zugriff" in low:
            typ = "Fehler"
        elif "warning" in low or "warnung" in low:
            typ = "Warnung"
        else:
            continue

        pfad_match = re.search(r"([A-Za-z]:\\[^\s\"'<>|]+|/[^\s\"'<>|]+|[^\s\"'<>|]+\.[A-Za-z0-9]{1,6})", line)
        datei_txt = pfad_match.group(1) if pfad_match else ""
        treffer.append({"typ": typ, "datei": datei_txt, "meldung": line})
    return treffer


def kopiere_ffs_konflikt_datei(quelle_basis: str, ziel_basis: str, rel_oder_pfad: str) -> tuple[bool, str]:
    src_root = Path((quelle_basis or "").strip())
    dst_root = Path((ziel_basis or "").strip())
    rel_raw = (rel_oder_pfad or "").strip().strip('"')
    if not rel_raw:
        return False, "Kein Dateipfad angegeben."

    rel_p = Path(rel_raw)
    if rel_p.is_absolute():
        try:
            rel_p = rel_p.relative_to(src_root)
        except ValueError:
            rel_p = Path(rel_p.name)

    src_file = src_root / rel_p
    dst_file = dst_root / rel_p
    if not src_file.exists() or not src_file.is_file():
        return False, f"Quelldatei nicht gefunden: {src_file}"
    try:
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dst_file)
        return True, f"Datei übernommen: {src_file} -> {dst_file}"
    except OSError as exc:
        return False, f"Kopieren fehlgeschlagen: {exc}"


def get_systemstatus_path(siu: SiuManager | None = None) -> Path:
    mgr = siu if siu is not None else SiuManager()
    return mgr.pfad_lokal / "systemstatus.json"


def get_pg_sqlite_cache_path(siu: SiuManager | None = None) -> Path:
    mgr = siu if siu is not None else SiuManager()
    return mgr.pfad_lokal / "pg_offline_cache.sqlite"


def _tcp_port_erreichbar_schnell(host: str, port: int, timeout_sek: float = 0.25) -> bool:
    h = (host or "").strip()
    p = int(port or 5432)
    if not h or p <= 0:
        return False

    wait_limit = min(max(0.15, float(timeout_sek or 0.25)), 0.5)
    if getattr(sys, "frozen", False):
        try:
            with socket.create_connection((h, p), timeout=wait_limit):
                return True
        except Exception:
            return False

    probe_code = (
        "import socket, sys; "
        "h, p, t = sys.argv[1], int(sys.argv[2]), float(sys.argv[3]); "
        "s = socket.create_connection((h, p), timeout=t); "
        "s.close(); "
        "sys.exit(0)"
    )
    py_exe = sys.executable or "python"
    if os.name == "nt":
        pyw = Path(py_exe).with_name("pythonw.exe")
        if pyw.exists():
            py_exe = str(pyw)

    creationflags = subprocess.CREATE_NO_WINDOW if (os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW")) else 0
    try:
        res = subprocess.run(
            [py_exe, "-c", probe_code, h, str(p), str(wait_limit)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=wait_limit + 0.15,
            check=False,
            creationflags=creationflags,
        )
        return res.returncode == 0
    except Exception:
        return False


def pruefe_netz_und_postgres_status(
    siu: SiuManager,
    pg_host: str = "",
    pg_port: int = 5432,
    timeout_sek: float = 1.0,
) -> dict[str, object]:
    netz_online = False
    netz_pfad_str = str(siu.pfad_netz) if siu.pfad_netz else ""
    try:
        if netz_pfad_str and netz_pfad_str != ".":
            netz_online = Path(netz_pfad_str).exists()
    except OSError:
        netz_online = False

    pg_online = False
    host_clean = (pg_host or "").strip()
    port_num = int(pg_port or 5432)
    if host_clean:
        pg_online = _tcp_port_erreichbar_schnell(host_clean, port_num, timeout_sek=min(float(timeout_sek or 1.0), 0.8))

    if pg_online and netz_online:
        farbe, code, text = "#16a34a", "GRUEN", "PG online | Netz online"
    elif pg_online and not netz_online:
        farbe, code, text = "#eab308", "GELB", "PG online | Netz offline"
    elif not pg_online and netz_online:
        farbe, code, text = "#2563eb", "BLAU", "PG offline | Netz online"
    else:
        farbe, code, text = "#dc2626", "ROT", "PG offline | Netz offline"

    status_daten: dict[str, object] = {
        "pg_online": pg_online,
        "netz_online": netz_online,
        "ampel_code": code,
        "ampel_farbe": farbe,
        "ampel_text": text,
        "pg_host": host_clean,
        "pg_port": port_num,
        "netz_pfad": netz_pfad_str,
        "aktualisiert": datetime.now().isoformat(timespec="seconds"),
    }

    try:
        status_file = get_systemstatus_path(siu)
        status_file.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(status_file, json.dumps(status_daten, indent=2, ensure_ascii=False).encode("utf-8"))
    except OSError:
        pass

    return status_daten


def lese_systemstatus(siu: SiuManager | None = None) -> dict[str, object]:
    status_file = get_systemstatus_path(siu)
    if status_file.exists():
        try:
            daten = json.loads(status_file.read_text(encoding="utf-8"))
            if isinstance(daten, dict):
                return daten
        except Exception:
            pass
    return {
        "pg_online": False,
        "netz_online": False,
        "ampel_code": "ROT",
        "ampel_farbe": "#dc2626",
        "ampel_text": "PG offline | Netz offline",
    }


def schreibe_systemstatus(
    siu: SiuManager,
    *,
    pg_online: bool,
    netz_online: bool,
    pg_host: str = "",
    pg_port: int = 5432,
) -> dict[str, object]:
    pg_ok = bool(pg_online)
    netz_ok = bool(netz_online)
    host_clean = (pg_host or "").strip()
    port_num = int(pg_port or 5432)
    netz_pfad_str = str(siu.pfad_netz) if siu.pfad_netz else ""

    if pg_ok and netz_ok:
        farbe, code, text = "#16a34a", "GRUEN", "PG online | Netz online"
    elif pg_ok and not netz_ok:
        farbe, code, text = "#eab308", "GELB", "PG online | Netz offline"
    elif not pg_ok and netz_ok:
        farbe, code, text = "#2563eb", "BLAU", "PG offline | Netz online"
    else:
        farbe, code, text = "#dc2626", "ROT", "PG offline | Netz offline"

    status_daten: dict[str, object] = {
        "pg_online": pg_ok,
        "netz_online": netz_ok,
        "ampel_code": code,
        "ampel_farbe": farbe,
        "ampel_text": text,
        "pg_host": host_clean,
        "pg_port": port_num,
        "netz_pfad": netz_pfad_str,
        "aktualisiert": datetime.now().isoformat(timespec="seconds"),
    }

    try:
        status_file = get_systemstatus_path(siu)
        status_file.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(status_file, json.dumps(status_daten, indent=2, ensure_ascii=False).encode("utf-8"))
    except OSError:
        pass

    return status_daten


def ist_systemstatus_online(siu: SiuManager | None = None) -> bool:
    st = lese_systemstatus(siu) or {}
    return bool(st.get("pg_online")) or bool(st.get("netz_online"))


def setze_systemstatus_online(
    siu: SiuManager,
    online: bool,
    *,
    pg_host: str = "",
    pg_port: int = 5432,
    netz_online: bool | None = None,
) -> dict[str, object]:
    aktuell = lese_systemstatus(siu) or {}
    pg_ok = bool(online)
    netz_ok = bool(online) if netz_online is None else bool(netz_online)
    host_eff = (pg_host or str(aktuell.get("pg_host") or "")).strip()
    port_eff = int(pg_port or aktuell.get("pg_port") or 5432)
    return schreibe_systemstatus(
        siu,
        pg_online=pg_ok,
        netz_online=netz_ok,
        pg_host=host_eff,
        pg_port=port_eff,
    )


def ist_ersteinrichtung_erforderlich(lokal_siu_pfad: Path | None = None) -> bool:
    basis_lokal = get_special_folder_26() / "SokoIur"
    pfad = Path(lokal_siu_pfad) if lokal_siu_pfad is not None else (basis_lokal / "lokal.siu")
    if not pfad.exists() and (pfad.parent / "Lokal.siu").exists():
        pfad = pfad.parent / "Lokal.siu"
    if not pfad.exists() or not pfad.is_file():
        return True
    cp = read_ini_safe(pfad)
    netz_val = get_ini_ci(cp, "Pfade", "Netz", "").strip()
    return not netz_val or netz_val == "."


def bring_window_to_foreground(hwnd: int) -> bool:
    if not _is_windows_fast() or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        sw_restore, sw_show = 9, 5
        if not user32.IsWindow(hwnd):
            return False
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, sw_restore)
        else:
            user32.ShowWindow(hwnd, sw_show)
        fg_hwnd = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        target_tid = user32.GetWindowThreadProcessId(hwnd, None)
        cur_tid = kernel32.GetCurrentThreadId()
        attached_fg = attached_target = False
        try:
            if fg_tid and fg_tid != cur_tid:
                attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            if target_tid and target_tid != cur_tid and target_tid != fg_tid:
                attached_target = bool(user32.AttachThreadInput(cur_tid, target_tid, True))
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            user32.SetFocus(hwnd)
        finally:
            if attached_fg:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
            if attached_target:
                user32.AttachThreadInput(cur_tid, target_tid, False)
        return bool(user32.IsWindow(hwnd))
    except Exception:
        return False


def _prozessname_fuer_hwnd(hwnd: int) -> str:
    if not _is_windows_fast() or not hwnd:
        return ""
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        pid = ctypes.wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        handle = kernel32.OpenProcess(0x1000, False, pid.value)
        if not handle:
            return ""
        try:
            size = ctypes.wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if hasattr(kernel32, "QueryFullProcessImageNameW"):
                if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    return Path(str(buf.value)).name.lower()
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        pass
    return ""


def find_calculator_window() -> int | None:
    """Sucht ein sichtbares Windows-Rechnerfenster (calc.exe / CalculatorApp / Rechner)."""
    if not _is_windows_fast():
        return None
    try:
        user32 = ctypes.windll.user32
        matches: list[int] = []
        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

        def _callback(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            titel_low = buf.value.strip().lower()
            proc = _prozessname_fuer_hwnd(int(hwnd))
            if proc in ("calc.exe", "calculatorapp.exe"):
                matches.append(int(hwnd))
                return True
            if proc == "applicationframehost.exe" and titel_low in ("rechner", "calculator"):
                matches.append(int(hwnd))
                return True
            if titel_low in ("rechner", "calculator") and proc in ("", "applicationframehost.exe"):
                matches.append(int(hwnd))
            return True

        user32.EnumWindows(enum_proc(_callback), 0)
        return matches[0] if matches else None
    except Exception:
        return None


def bring_calculator_to_foreground() -> bool:
    """Bringt ein bereits laufendes Rechnerfenster in den Vordergrund."""
    hwnd = find_calculator_window()
    if not hwnd:
        return False
    return bring_window_to_foreground(hwnd)


def zentriere_fenster_ueber_parent(
    fenster: object,
    parent: object | None = None,
    *,
    min_x: int = -3200,
    min_y: int = -3200,
) -> None:
    if fenster is None:
        return
    try:
        if not fenster.winfo_exists():  # type: ignore[attr-defined]
            return
        fenster.update_idletasks()  # type: ignore[attr-defined]
        w = int(fenster.winfo_reqwidth() or fenster.winfo_width() or 300)  # type: ignore[attr-defined]
        h = int(fenster.winfo_reqheight() or fenster.winfo_height() or 200)  # type: ignore[attr-defined]
        cur_w = int(fenster.winfo_width())  # type: ignore[attr-defined]
        cur_h = int(fenster.winfo_height())  # type: ignore[attr-defined]
        if cur_w > 1:
            w = cur_w
        if cur_h > 1:
            h = cur_h
        sw = int(fenster.winfo_screenwidth())  # type: ignore[attr-defined]
        sh = int(fenster.winfo_screenheight())  # type: ignore[attr-defined]
        ref = parent if parent is not None else getattr(fenster, "master", None)
        has_parent_pos = False
        px = py = pw = ph = 0
        if ref is not None:
            try:
                if ref.winfo_exists() and ref.state() != "iconic":
                    ref.update_idletasks()
                    pw = int(ref.winfo_width())
                    ph = int(ref.winfo_height())
                    px = int(ref.winfo_rootx())
                    py = int(ref.winfo_rooty())
                    if pw > 1 and ph > 1:
                        has_parent_pos = True
            except Exception:
                has_parent_pos = False
        if has_parent_pos:
            x, y = px + (pw - w) // 2, py + (ph - h) // 2
        else:
            x, y = (sw - w) // 2, (sh - h) // 2
        x = max(min_x, min(x, max(min_x, sw - w - 16)))
        y = max(min_y, min(y, max(min_y, sh - h - 40)))
        fenster.geometry(f"{w}x{h}+{x}+{y}")  # type: ignore[attr-defined]
        fenster.lift()  # type: ignore[attr-defined]
    except Exception:
        pass


def formatiere_datum_oder_serial(
    raw_val: object,
    *,
    allow_unix_seconds: bool = True,
    max_ole_days: int = 200_000,
    default: str = "",
) -> str:
    if raw_val is None or isinstance(raw_val, bool):
        return default
    if isinstance(raw_val, datetime):
        return raw_val.strftime("%d.%m.%Y")
    if isinstance(raw_val, date):
        return raw_val.strftime("%d.%m.%Y")
    if isinstance(raw_val, (int, float, Decimal)):
        try:
            num = float(raw_val)
        except (ValueError, TypeError, OverflowError):
            return default
        if not (num == num and abs(num) != float("inf")):
            return default
        if allow_unix_seconds and 1_000_000_000.0 <= num <= 4_102_444_800.0:
            try:
                return datetime.fromtimestamp(num).strftime("%d.%m.%Y")
            except (ValueError, OSError, OverflowError):
                return default
        if 1.0 <= num <= float(max_ole_days):
            try:
                return (OLE_EPOCH + timedelta(days=num)).strftime("%d.%m.%Y")
            except (ValueError, OverflowError):
                return default
        return default
    txt = str(raw_val).strip()
    if not txt or txt.lower() in ("none", "null", "nat", "nan"):
        return default
    if re.fullmatch(r"[+-]?\d+(?:[.,]\d+)?", txt):
        try:
            num_s = float(txt.replace(",", "."))
        except ValueError:
            return default
        return formatiere_datum_oder_serial(num_s, allow_unix_seconds=allow_unix_seconds, max_ole_days=max_ole_days, default=default)
    dt_parsed, _ = parse_cx_serial_datum(txt)
    if dt_parsed is not None:
        return dt_parsed.strftime("%d.%m.%Y")
    return txt.split(" ", 1)[0].split("T", 1)[0]


def _ensure_rtf_stack(stack: list[list[Any]]) -> list[Any]:
    if not stack:
        stack.append([False, 1, False])
    top = stack[-1]
    if not isinstance(top, list):
        top = [False, 1, False]
        stack[-1] = top
    while len(top) < 3:
        top.append(False)
    top[0] = bool(top[0])
    try:
        top[1] = max(0, int(top[1]))
    except (TypeError, ValueError):
        top[1] = 1
    top[2] = bool(top[2])
    return top


def rtf_zu_klartext(roh_text: str) -> str:
    if not roh_text:
        return ""
    try:
        if "{\\rtf" not in roh_text and not roh_text.lstrip().startswith("{\\rtf"):
            return roh_text
        skip_destinations = {
            "fonttbl", "colortbl", "stylesheet", "info", "pict", "object",
            "header", "footer", "headerl", "headerr", "headerf",
            "footerl", "footerr", "footerf", "fldinst", "xmlnstbl",
            "listtable", "listoverridetable", "rsidtbl", "mmathPr",
        }
        stack: list[list[Any]] = [[False, 1, False]]
        out_chars: list[str] = []
        i, n = 0, len(roh_text)
        skip_next_chars = 0
        while i < n:
            top = _ensure_rtf_stack(stack)
            ch = roh_text[i]
            if ch == "{":
                stack.append([bool(top[0]), int(top[1]), False])
                i += 1
                continue
            if ch == "}":
                if len(stack) > 1:
                    stack.pop()
                i += 1
                continue
            if ch == "\\":
                if i + 1 >= n:
                    break
                nxt = roh_text[i + 1]
                if nxt == "*":
                    top[2] = True
                    i += 2
                    continue
                if nxt in ("\\", "{", "}"):
                    i += 2
                    if not top[0]:
                        if skip_next_chars > 0:
                            skip_next_chars -= 1
                        else:
                            out_chars.append(nxt)
                    top[2] = False
                    continue
                if nxt == "'" and i + 3 < n:
                    hex_part = roh_text[i + 2 : i + 4]
                    i += 4
                    if not top[0]:
                        if skip_next_chars > 0:
                            skip_next_chars -= 1
                        else:
                            try:
                                out_chars.append(bytes.fromhex(hex_part).decode("cp1252", errors="replace"))
                            except ValueError:
                                pass
                    top[2] = False
                    continue
                if nxt in ("\r", "\n"):
                    i += 2
                    if not top[0]:
                        out_chars.append("\n")
                    top[2] = False
                    continue
                m_word = re.match(r"\\([a-zA-Z]+)(-?\d+)? ?", roh_text[i : min(n, i + 64)])
                if m_word:
                    word, num_str = m_word.group(1), m_word.group(2)
                    i += m_word.end()
                    if top[2] or word.lower() in skip_destinations:
                        top[0] = True
                    top[2] = False
                    if top[0]:
                        continue
                    w_low = word.lower()
                    if w_low == "uc" and num_str is not None:
                        try:
                            top[1] = max(0, int(num_str))
                        except ValueError:
                            pass
                    elif w_low == "u" and num_str is not None:
                        try:
                            code = int(num_str)
                            if code < 0:
                                code += 65536
                            if 0 <= code <= 0x10FFFF:
                                out_chars.append(chr(code))
                            skip_next_chars = int(top[1])
                        except ValueError:
                            pass
                    elif w_low in ("par", "line", "br"):
                        out_chars.append("\n")
                    elif w_low == "tab":
                        out_chars.append("    ")
                    elif w_low == "emdash":
                        out_chars.append("—")
                    elif w_low == "endash":
                        out_chars.append("–")
                    elif w_low == "lquote":
                        out_chars.append("‘")
                    elif w_low == "rquote":
                        out_chars.append("’")
                    elif w_low == "ldblquote":
                        out_chars.append("“")
                    elif w_low == "rdblquote":
                        out_chars.append("”")
                    elif w_low == "bullet":
                        out_chars.append("•")
                    continue
                i += 2
                if not top[0]:
                    if nxt == "~":
                        out_chars.append(" ")
                    elif nxt == "_":
                        out_chars.append("-")
                top[2] = False
                continue
            i += 1
            if ch in ("\r", "\n"):
                continue
            if not top[0]:
                if skip_next_chars > 0:
                    skip_next_chars -= 1
                else:
                    out_chars.append(ch)
            top[2] = False
        raw_out = "".join(out_chars)
        zeilen = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw_out.splitlines()]
        return "\n".join(ln for ln in zeilen if ln)
    except Exception:
        return ""


OFFLINE_PG_SEKTION = "OfflinePostgres"
DB_MODUS_SEKTION = "DatenbankModus"


def lese_aktiven_db_modus(siu: SiuManager | None = None) -> str:
    mgr = siu if siu is not None else SiuManager()
    cp = read_ini_safe(mgr.lokal_siu_path)
    raw = get_ini_ci(cp, DB_MODUS_SEKTION, "Aktiv", "").strip().lower()
    if raw in ("offline", "local_pg", "offline_postgres", "1", "true"):
        return "offline"
    return "network"


def setze_aktiven_db_modus(modus: str, siu: SiuManager | None = None) -> str:
    mgr = siu if siu is not None else SiuManager()
    ziel = (
        "offline"
        if str(modus or "").strip().lower() in ("offline", "local_pg", "offline_postgres", "1", "true")
        else "network"
    )
    cp = read_ini_safe(mgr.lokal_siu_path)
    if not cp.has_section(DB_MODUS_SEKTION):
        cp.add_section(DB_MODUS_SEKTION)
    cp.set(DB_MODUS_SEKTION, "Aktiv", ziel)
    write_ini_cp1252(mgr.lokal_siu_path, cp)
    return ziel


def lade_offline_pg_konfig(siu: SiuManager | None = None) -> dict[str, Any]:
    mgr = siu if siu is not None else SiuManager()
    cp = read_ini_safe(mgr.lokal_siu_path)
    host = get_ini_ci(cp, OFFLINE_PG_SEKTION, "Host", "127.0.0.1") or "127.0.0.1"
    port = max(1, min(65535, get_int_flexible(cp, OFFLINE_PG_SEKTION, "Port", 5432)))
    dbname = get_ini_ci(cp, OFFLINE_PG_SEKTION, "Datenbank", "sokoiur_offline") or "sokoiur_offline"
    user_lc = get_ini_ci(cp, OFFLINE_PG_SEKTION, "BenutzerKleinschreibung", "1").strip() == "1"
    user_raw = get_ini_ci(cp, OFFLINE_PG_SEKTION, "Benutzer", "postgres") or "postgres"
    user = user_raw.lower() if user_lc else user_raw
    raw_pw = get_ini_ci(cp, OFFLINE_PG_SEKTION, "Passwort", "")
    pw_enc = get_ini_ci(cp, OFFLINE_PG_SEKTION, "PasswortVerschluesselt", "1").strip() == "1"
    sslmode = get_ini_ci(cp, OFFLINE_PG_SEKTION, "SslMode", "prefer") or "prefer"
    clean_h = re.sub(r"[^A-Za-z0-9_.-]", "_", host.strip() or "localhost")
    clean_u = re.sub(r"[^A-Za-z0-9_.-]", "_", user.strip().lower() or "postgres")
    cred_target = get_ini_ci(cp, OFFLINE_PG_SEKTION, "CredTarget", "") or f"SokoIur_OfflinePG:{clean_h}:{clean_u}"
    password = resolve_pg_password(raw_pw, cred_target=cred_target)
    return {
        "host": host,
        "port": port,
        "dbname": dbname,
        "user": user,
        "user_lowercase": user_lc,
        "password": password,
        "password_encrypted": pw_enc,
        "sslmode": sslmode,
        "cred_target": cred_target,
    }


def speichere_offline_pg_konfig(
    *,
    host: str,
    port: int,
    dbname: str,
    user: str,
    password: str,
    user_lowercase: bool = True,
    password_encrypted: bool = True,
    sslmode: str = "prefer",
    siu: SiuManager | None = None,
) -> dict[str, Any]:
    mgr = siu if siu is not None else SiuManager()
    host_clean = (host or "127.0.0.1").strip()
    port_num = max(1, min(65535, int(port or 5432)))
    db_clean = (dbname or "sokoiur_offline").strip()
    user_clean = (user or "postgres").strip()
    if user_lowercase:
        user_clean = user_clean.lower()
    ssl_clean = (sslmode or "prefer").strip() or "prefer"

    clean_h = re.sub(r"[^A-Za-z0-9_.-]", "_", host_clean or "localhost")
    clean_u = re.sub(r"[^A-Za-z0-9_.-]", "_", user_clean.lower() or "postgres")
    cred_target = f"SokoIur_OfflinePG:{clean_h}:{clean_u}"
    pw_stored = DpapiSecretStore.protect(password) if (password_encrypted and password) else password

    cp = read_ini_safe(mgr.lokal_siu_path)
    if not cp.has_section(OFFLINE_PG_SEKTION):
        cp.add_section(OFFLINE_PG_SEKTION)
    cp.set(OFFLINE_PG_SEKTION, "Host", host_clean)
    cp.set(OFFLINE_PG_SEKTION, "Port", str(port_num))
    cp.set(OFFLINE_PG_SEKTION, "Datenbank", db_clean)
    cp.set(OFFLINE_PG_SEKTION, "Benutzer", user_clean)
    cp.set(OFFLINE_PG_SEKTION, "BenutzerKleinschreibung", "1" if user_lowercase else "0")
    cp.set(OFFLINE_PG_SEKTION, "Passwort", pw_stored)
    cp.set(OFFLINE_PG_SEKTION, "PasswortVerschluesselt", "1" if password_encrypted else "0")
    cp.set(OFFLINE_PG_SEKTION, "CredTarget", cred_target)
    cp.set(OFFLINE_PG_SEKTION, "SslMode", ssl_clean)
    write_ini_cp1252(mgr.lokal_siu_path, cp)

    return {
        "host": host_clean,
        "port": port_num,
        "dbname": db_clean,
        "user": user_clean,
        "user_lowercase": user_lowercase,
        "password": password,
        "password_encrypted": password_encrypted,
        "sslmode": ssl_clean,
        "cred_target": cred_target,
    }


def ist_offline_pg_konfiguriert(siu: SiuManager | None = None) -> bool:
    mgr = siu if siu is not None else SiuManager()
    cp = read_ini_safe(mgr.lokal_siu_path)
    if not cp.has_section(OFFLINE_PG_SEKTION):
        return False
    host = get_ini_ci(cp, OFFLINE_PG_SEKTION, "Host", "").strip()
    dbname = get_ini_ci(cp, OFFLINE_PG_SEKTION, "Datenbank", "").strip()
    return bool(host and dbname)


def get_offline_pg_journal_path(siu: SiuManager | None = None) -> Path:
    mgr = siu if siu is not None else SiuManager()
    return mgr.pfad_lokal / "offline_pg_journal.json"


def lese_aktiven_basis_pfad(siu: SiuManager | None = None) -> Path:
    mgr = siu if siu is not None else SiuManager()
    mgr.reload()
    cp = read_ini_safe(mgr.lokal_siu_path)
    modus = lese_aktiven_db_modus(mgr)
    if modus == "offline" and ist_offline_pg_konfiguriert(mgr):
        off_netz = get_ini_ci(cp, "Pfade", "OfflineNetz", "").strip()
        if off_netz:
            return Path(off_netz)
        off_alt = get_ini_ci(cp, "Pfade", "Offline", "").strip()
        if off_alt:
            p_alt = Path(off_alt)
            return p_alt if p_alt.suffix.lower() != ".sqlite" else p_alt.parent
        if mgr.pfad_offline and str(mgr.pfad_offline) != ".":
            p_off = Path(mgr.pfad_offline)
            if p_off.suffix.lower() != ".sqlite" and p_off.parent != mgr.pfad_lokal:
                return p_off
            if p_off.parent != mgr.pfad_lokal:
                return p_off.parent
    return mgr.pfad_netz