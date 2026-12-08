#!/usr/bin/env python3
"""Проверка установки и запуска пакетов Windows и macOS из прогона выпуска."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def run(command, log, *, timeout=60, env=None):
    with log.open("wb") as output:
        subprocess.run(
            command, check=True, timeout=timeout, env=env,
            stdout=output, stderr=subprocess.STDOUT,
        )
    return log.read_text(encoding="utf-8", errors="replace").strip()


def verify_assets(directory, platform, names):
    # Сверяем именно те файлы, которые затем установим или запустим.
    sums = {}
    for line in (directory / f"SHA256SUMS-{platform}.txt").read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64}) [ *](.+)", line)
        if match:
            digest, name = match.groups()
            sums[name] = digest
    for name in names:
        with (directory / name).open("rb") as asset:
            actual = hashlib.file_digest(asset, "sha256").hexdigest()
        if sums.get(name) != actual:
            raise RuntimeError(f"Контрольная сумма пакета не совпала: {name}")


def smoke(binary, version, platform, package_format, work, reports):
    # Свой каталог на каждый запуск исключает конфликт экземпляров и старый отчёт.
    env = dict(os.environ, DESKTOP_APP_HOME=str(work / package_format))
    expected_version = f" {version} ({platform}/"
    actual_version = run([binary, "--version"], reports / f"{package_format}-version.log", env=env)
    if expected_version not in actual_version or not actual_version.endswith(f"; {package_format})"):
        raise RuntimeError(f"Неверная версия или формат {package_format}: {actual_version}")

    report_file = reports / f"{package_format}-report.json"
    run(
        [binary, "--smoke-report", report_file, "--smoke-timeout", "45s"],
        reports / f"{package_format}-smoke.log",
        timeout=75, env=env,
    )
    report = json.loads(report_file.read_text(encoding="utf-8"))
    if report.get("passed") is not True or report.get("frontendReady") is not True or report.get("version") != version:
        raise RuntimeError(f"Нет подтверждения запуска окна и ответа фронтенда для {package_format}")
    print(f"{actual_version} — окно открылось, фронтенд ответил", flush=True)


def check_windows(directory, app, product, version, work, reports):
    installer = f"{app}-{version}-windows-amd64-setup.exe"
    portable = f"{app}-{version}-windows-amd64.exe"
    verify_assets(directory, "windows", (installer, portable))

    # Проверяем штатный пользовательский путь NSIS. Установщик также создаёт
    # ярлыки и запись удаления, поэтому задачу запускают в чистом профиле.
    installed = Path(os.environ["LOCALAPPDATA"]) / "Programs" / product
    if installed.exists():
        raise RuntimeError(f"Каталог установленного приложения уже существует: {installed}")
    run([directory / installer, "/S"], reports / "nsis-install.log", timeout=120)
    smoke(installed / f"{app}.exe", version, "windows", "nsis", work, reports)
    smoke(directory / portable, version, "windows", "exe", work, reports)


def check_macos(directory, app, version, work, reports):
    dmg = f"{app}-{version}-macos-universal.dmg"
    verify_assets(directory, "macos", (dmg,))
    mount = work / "mount"
    bundle = work / f"{app}.app"
    mount.mkdir()
    run(
        ["hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", mount, directory / dmg],
        reports / "dmg-attach.log",
    )
    try:
        apps = list(mount.glob("*.app"))
        if len(apps) != 1:
            raise RuntimeError("В образе dmg ожидался один пакет .app")
        # Копируем .app целиком, как при установке с образа. Проверка запуска
        # использует скопированный пакет после отключения исходного образа.
        run(["ditto", apps[0], bundle], reports / "dmg-copy.log")
    finally:
        run(["hdiutil", "detach", mount], reports / "dmg-detach.log")
    smoke(bundle / "Contents" / "MacOS" / app, version, "darwin", "dmg", work, reports)


def main():
    directory = Path(os.environ["PACKAGE_SMOKE_ARTIFACTS"]).resolve(strict=True)
    version = os.environ["PACKAGE_SMOKE_VERSION"]
    app = os.environ["PACKAGE_SMOKE_APP"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError(f"Для проверки пакетов нужна версия X.Y.Z: {version}")
    reports_root = Path(".task/smoke-package")
    reports_root.mkdir(parents=True, exist_ok=True)
    reports = Path(tempfile.mkdtemp(dir=reports_root)).resolve()
    print(f"Отчёты проверки: {reports}", flush=True)
    with tempfile.TemporaryDirectory(prefix=f"{app}-package-smoke-") as work_dir:
        work = Path(work_dir)
        if sys.platform == "win32":
            check_windows(directory, app, os.environ["PACKAGE_SMOKE_PRODUCT"], version, work, reports)
        elif sys.platform == "darwin":
            check_macos(directory, app, version, work, reports)
        else:
            raise RuntimeError("Проверка пакетов доступна на Windows и macOS")


if __name__ == "__main__":
    main()
