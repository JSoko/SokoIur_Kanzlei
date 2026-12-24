# -*- coding: utf-8 -*-
"""Integrationshelfer für si_konfig: Thunderbird-Brücke (Native Messaging Host + XPI) einrichten & prüfen."""
from __future__ import annotations

import json
import platform
import subprocess
import sys
from pathlib import Path

HOST_NAME = "de.sokoiur.akte_bridge"


def ermittle_bridge_verzeichnis(prog_dir: Path | None = None) -> Path:
    kandidaten: list[Path] = []
    if prog_dir:
        kandidaten.append(Path(prog_dir) / "thunderbird_bridge")
    if getattr(sys, "frozen", False):
        kandidaten.append(Path(sys.executable).resolve().parent / "thunderbird_bridge")
    here = Path(__file__).resolve().parent
    kandidaten.extend([
        here,
        here / "thunderbird_bridge",
        Path(r"C:\Program Files\si_akte\thunderbird_bridge"),
    ])
    for cand in kandidaten:
        if cand.exists() and cand.is_dir():
            return cand
    return Path(r"C:\Program Files\si_akte\thunderbird_bridge")


def pruefe_thunderbird_bridge_status(prog_dir: Path | None = None) -> dict[str, object]:
    bridge_dir = ermittle_bridge_verzeichnis(prog_dir)
    host_exe = bridge_dir / "sokoiur_tb_host.exe"
    host_json = bridge_dir / "sokoiur_tb_host.json"
    xpi_file = bridge_dir / "sokoiur_akte_tb.xpi"

    reg_pfad = ""
    reg_scope = ""
    if platform.system() == "Windows":
        try:
            import winreg
            for hive, scope, sub in (
                (winreg.HKEY_CURRENT_USER, "HKCU", rf"SOFTWARE\Mozilla\NativeMessagingHosts\{HOST_NAME}"),
                (winreg.HKEY_LOCAL_MACHINE, "HKLM", rf"SOFTWARE\Mozilla\NativeMessagingHosts\{HOST_NAME}"),
            ):
                try:
                    with winreg.OpenKey(hive, sub) as k:
                        val, _ = winreg.QueryValueEx(k, "")
                        if val:
                            reg_pfad = str(val)
                            reg_scope = scope
                            break
                except OSError:
                    continue
        except Exception:
            pass

    return {
        "bridge_dir": str(bridge_dir),
        "host_exe": str(host_exe),
        "host_exe_ok": host_exe.exists(),
        "host_json": str(host_json),
        "host_json_ok": host_json.exists(),
        "xpi_file": str(xpi_file),
        "xpi_ok": xpi_file.exists(),
        "reg_scope": reg_scope,
        "reg_pfad": reg_pfad,
        "reg_ok": bool(reg_pfad and Path(reg_pfad).exists()),
    }


def installiere_thunderbird_bridge(
    prog_dir: Path | None = None,
    systemweit_hklm: bool = False,
    starte_thunderbird_mit_xpi: bool = True,
) -> dict[str, object]:
    if platform.system() != "Windows":
        raise RuntimeError("Die automatische Registry-Einrichtung wird nur unter Windows unterstützt.")

    bridge_dir = ermittle_bridge_verzeichnis(prog_dir)
    bridge_dir.mkdir(parents=True, exist_ok=True)
    host_exe = (bridge_dir / "sokoiur_tb_host.exe").resolve()
    host_json = (bridge_dir / "sokoiur_tb_host.json").resolve()
    xpi_file = (bridge_dir / "sokoiur_akte_tb.xpi").resolve()

    if not host_exe.exists():
        raise FileNotFoundError(
            f"Kompilierter Native-Messaging-Host fehlt:\n{host_exe}\n\n"
            "Bitte zuerst build_sokoiur_tb_host.cmd ausführen oder Updatepaket einspielen."
        )

    manifest_daten = {
        "name": HOST_NAME,
        "description": "SokoIur Akte Native Messaging Host",
        "path": str(host_exe),
        "type": "stdio",
        "allowed_extensions": ["sokoiur-akte@6078.de"],
    }
    host_json.write_text(json.dumps(manifest_daten, ensure_ascii=False, indent=2), encoding="utf-8")

    import winreg
    hive = winreg.HKEY_LOCAL_MACHINE if systemweit_hklm else winreg.HKEY_CURRENT_USER
    subkey = rf"SOFTWARE\Mozilla\NativeMessagingHosts\{HOST_NAME}"
    with winreg.CreateKey(hive, subkey) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, str(host_json))

    tb_gestartet = False
    if starte_thunderbird_mit_xpi and xpi_file.exists():
        for tb_cand in (
            Path(r"C:\Program Files\Mozilla Thunderbird\thunderbird.exe"),
            Path(r"C:\Program Files (x86)\Mozilla Thunderbird\thunderbird.exe"),
        ):
            if tb_cand.exists():
                subprocess.Popen([str(tb_cand), str(xpi_file)], cwd=str(tb_cand.parent))
                tb_gestartet = True
                break

    return {
        "ok": True,
        "host_json": str(host_json),
        "host_exe": str(host_exe),
        "xpi_file": str(xpi_file),
        "scope": "HKLM" if systemweit_hklm else "HKCU",
        "thunderbird_gestartet": tb_gestartet,
    }


def entferne_thunderbird_bridge(systemweit_hklm: bool = False) -> None:
    if platform.system() != "Windows":
        return
    import winreg
    hive = winreg.HKEY_LOCAL_MACHINE if systemweit_hklm else winreg.HKEY_CURRENT_USER
    subkey = rf"SOFTWARE\Mozilla\NativeMessagingHosts\{HOST_NAME}"
    try:
        winreg.DeleteKey(hive, subkey)
    except OSError:
        pass
