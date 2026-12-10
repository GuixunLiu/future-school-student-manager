"""Build update.json from a signed APK. Only the manifest is printed."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess


def manifest(apk, aapt, notes):
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,95}\.apk", apk.name):
        raise ValueError("Use an APK filename containing only letters, digits, dots, underscores and dashes.")
    if len(notes) > 2000:
        raise ValueError("Update notes must be at most 2,000 characters.")
    if not 0 < apk.stat().st_size <= 512 * 1024 * 1024:
        raise ValueError("APK size is outside the supported range.")
    info = subprocess.check_output([aapt, "dump", "badging", str(apk)], encoding="utf-8")
    package = re.search(r"^package: name='([^']+)' versionCode='([0-9]+)' versionName='([^']*)'", info, re.M)
    if package is None:
        raise ValueError("Cannot read package name and version from the APK.")
    application_id, version_code, version_name = package.groups()
    if not (application_id == "cn.mashangchengzhang.studentmanager" and version_name.strip()
            and len(version_name) <= 80 and 0 < int(version_code) <= 2147483647):
        raise ValueError("Expected a release APK of the Future School app.")
    digest = hashlib.sha256()
    with apk.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return {"applicationId": application_id, "versionCode": int(version_code),
            "versionName": version_name, "apk": apk.name, "sha256": digest.hexdigest(), "notes": notes}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path)
    parser.add_argument("--aapt", required=True, help="Android SDK build-tools aapt executable")
    parser.add_argument("--notes", default="")
    parser.add_argument("--output", type=Path, required=True, help="Location of update.json")
    options = parser.parse_args()
    result = manifest(options.apk, options.aapt, options.notes)
    options.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
