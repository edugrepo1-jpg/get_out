#!/usr/bin/env python3
"""Check the signed, non-installable r8s probe from a GitHub Release draft."""

from datetime import datetime, timezone
import hashlib
import hmac
import importlib.util
import json
import os
from pathlib import Path
import re
import tempfile
import urllib.request
from zipfile import ZipFile

spec = importlib.util.spec_from_file_location(
    "intake", Path(__file__).with_name("signed-ota-intake.py")
)
intake = importlib.util.module_from_spec(spec)
spec.loader.exec_module(intake)

ASSET = "sleepyhead-r8s-recovery-probe.zip"
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


FILES = {
    intake.DESCRIPTOR,
    intake.METADATA,
    "META-INF/com/google/android/updater-script",
}


def main():
    release_id = int(os.environ["PROBE_RELEASE"])
    repo = os.environ["GITHUB_REPOSITORY"]
    if repo != intake.REPO or not 0 < release_id <= intake.SEQUENCE_LIMIT:
        raise ValueError("Unexpected repository or Release ID")
    unsigned_hash = os.environ["PROBE_UNSIGNED_SHA256"]
    if not intake.SHA256.fullmatch(unsigned_hash):
        raise ValueError("Invalid original package SHA-256")
    release = intake.github.gh_json(f"repos/{repo}/releases/{release_id}")
    if (
        release["id"] != release_id
        or not release["draft"]
        or not release["prerelease"]
        or not re.fullmatch(r"r8s-recovery-probe-[0-9]{8}t[0-9]{6}z", release["tag_name"])
        or len(release["assets"]) != 1
    ):
        raise ValueError("The probe must be a separate unpublished GitHub draft")
    asset = intake.unique_asset(release["assets"], ASSET)
    if asset["state"] != "uploaded":
        raise ValueError("The signed probe asset is not available")
    payload = intake.fetch_small(f"repos/{repo}/releases/assets/{asset['id']}", asset)
    pins = json.loads(
        (Path(__file__).resolve().parents[1] / "ota/recovery-cert-sha256.json").read_text()
    )
    with tempfile.TemporaryDirectory() as directory:
        package = Path(directory) / ASSET
        package.write_bytes(payload)
        with ZipFile(package) as archive:
            if len(archive.namelist()) != len(FILES) or set(archive.namelist()) != FILES:
                raise ValueError("The probe has unexpected entries or flashable content")
            descriptor = intake.read_zip_json(archive, intake.DESCRIPTOR, 4096)
            if descriptor.get("testOnly") is not True:
                raise ValueError("The archive is not marked test-only")
            if archive.testzip() is not None:
                raise ValueError("The probe ZIP failed CRC verification")
        facts = intake.zip_identity(package)
        if (facts["device"], facts["model"], facts["metadata"]["version"]) != (
            "r8s",
            "SM-G780F",
            "diagnostico-r8s",
        ):
            raise ValueError("Unexpected probe device, model or version")
        # The unsigned ZIP size is the size minus the Android comment. The expected
        # SHA-256 was calculated at signing and is checked while verifying the CMS.
        with ZipFile(package) as archive:
            facts["unsignedSize"] = len(payload) - len(archive.comment)
        facts["unsignedSha256"] = unsigned_hash
        size, digest = intake.verify_package(package, facts, pins["r8s"])

    report = json.dumps(
        {
            "repository": {"full_name": repo},
            "device": "r8s",
            "model": "SM-G780F",
            "run": int(os.environ["GITHUB_RUN_ID"]),
            "release": release_id,
            "sha256": digest,
            "size": size,
            "checkedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "productionRejected": True,
        }
    ).encode()
    signature = hmac.new(
        os.environ["STUDIO_SECRET"].encode(), report, hashlib.sha256
    ).hexdigest()
    request = urllib.request.Request(
        "https://sleepyheadproject.pages.dev/hooks/studio/github",
        data=report,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "Sleepyhead-Recovery-Probe/1.0",
            "X-GitHub-Event": "studio_recovery_probe",
            "X-Hub-Signature-256": "sha256=" + signature,
        },
    )
    opener = urllib.request.build_opener(NoRedirect())
    with opener.open(request, timeout=20) as reply:
        if reply.status != 202:
            raise ValueError("Studio did not acknowledge the probe report")
    print(f"Recovery signature and GitHub asset verified for SM-G780F: {size} bytes, {digest}.")
    print("Studio accepted the test-only report. The GitHub Release remains a draft.")


if __name__ == "__main__":
    main()
