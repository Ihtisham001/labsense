"""Build and verify a reproducible LabSense staging release-candidate deployment package.

Collects verified deployment configs, hash-pinned lockfiles, Alembic migrations, Dockerfiles,
Nginx staging TLS config, AWS IAM/KMS/monitoring templates, operational scripts, and runbooks
into a clean bundle with deterministic SHA256SUMS and MANIFEST.json.

Strictly excludes `.env`, private keys, certificates, virtualenvs, `node_modules`, and `.git`.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from verify_cloud_staging_preflight import run_preflight  # noqa: E402

DEPLOYMENT_FILES = (
    ".env.example",
    ".env.staging.example",
    ".gitleaks.toml",
    ".github/workflows/ci.yml",
    "docker-compose.yml",
    "docker-compose.staging.yml",
    "docker-compose.staging-tls.yml",
    "backend/Dockerfile",
    "backend/alembic.ini",
    "backend/requirements.txt",
    "backend/requirements.lock",
    "frontend/Dockerfile",
    "frontend/package.json",
    "frontend/package-lock.json",
    "frontend/next.config.ts",
    "docs/architecture.md",
    "docs/database-schema.md",
    "docs/deployment-and-dr.md",
    "docs/security-and-compliance.md",
    "docs/staging-preparation-07a.md",
    "docs/release-candidate-07c.md",
)

DEPLOYMENT_DIRS = (
    "backend/alembic",
    "backend/scripts",
    "infrastructure/aws",
    "infrastructure/postgres",
    "infrastructure/staging",
)

PROHIBITED_NAMES = {".env", ".git", "node_modules", ".venv", "__pycache__", ".pytest_cache"}
PROHIBITED_SUFFIXES = (".pem", ".key", ".crt", ".p12", ".pfx", ".pyc", ".pyo")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_prohibited(rel_path: Path) -> bool:
    for part in rel_path.parts:
        if part in PROHIBITED_NAMES or part.startswith(".env.") and part not in {
            ".env.example",
            ".env.staging.example",
        }:
            return True
        if part == "certs":
            return True
    return rel_path.suffix.lower() in PROHIBITED_SUFFIXES or rel_path.name == ".DS_Store"


def _git_head_short() -> str:
    res = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    return res.stdout.strip() if res.returncode == 0 else "unknown"


def build_rc_package(*, tag: str, output_dir: Path) -> dict[str, object]:
    preflight = run_preflight()
    bundle_name = f"labsense-rc-{tag}"
    bundle_dir = output_dir / bundle_name
    if bundle_dir.exists():
        shutil.rmtree(bundle_dir)
    bundle_dir.mkdir(parents=True, exist_ok=True)

    copied: list[Path] = []
    for rel_str in DEPLOYMENT_FILES:
        src = REPO_ROOT / rel_str
        if not src.is_file():
            raise FileNotFoundError(f"Missing required RC deployment file: {rel_str}")
        rel = Path(rel_str)
        if _is_prohibited(rel):
            raise ValueError(f"Refusing prohibited path in RC bundle: {rel_str}")
        dst = bundle_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied.append(rel)

    for dir_str in DEPLOYMENT_DIRS:
        src_dir = REPO_ROOT / dir_str
        if not src_dir.is_dir():
            raise FileNotFoundError(f"Missing required RC deployment directory: {dir_str}")
        for root, dirs, files in os.walk(src_dir):
            dirs[:] = sorted(d for d in dirs if d not in PROHIBITED_NAMES and d != "certs")
            for fname in sorted(files):
                src_file = Path(root) / fname
                rel = src_file.relative_to(REPO_ROOT)
                if _is_prohibited(rel):
                    continue
                dst = bundle_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dst)
                copied.append(rel)

    unique_rels = sorted(set(copied), key=lambda p: p.as_posix())
    checksum_lines: list[str] = []
    for rel in unique_rels:
        digest = _sha256_file(bundle_dir / rel)
        checksum_lines.append(f"{digest}  {rel.as_posix()}")

    sums_path = bundle_dir / "SHA256SUMS"
    sums_path.write_text("\n".join(checksum_lines) + "\n", encoding="utf-8")

    manifest = {
        "release_candidate_tag": tag,
        "git_head_short": _git_head_short(),
        "alembic_head": "0021_residual_security",
        "artifact_count": len(unique_rels),
        "sha256sums_digest": _sha256_file(sums_path),
        "preflight": preflight,
    }
    manifest_path = bundle_dir / "MANIFEST.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    archive_path = output_dir / f"{bundle_name}.tar.gz"
    with gzip.GzipFile(filename="", fileobj=archive_path.open("wb"), mode="wb", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w") as tar:
            for item in sorted(bundle_dir.rglob("*"), key=lambda p: p.as_posix()):
                arcname = Path(bundle_name) / item.relative_to(bundle_dir)
                tarinfo = tar.gettarinfo(item, arcname=arcname.as_posix())
                tarinfo.uid = 0
                tarinfo.gid = 0
                tarinfo.uname = "root"
                tarinfo.gname = "root"
                tarinfo.mtime = 0
                if item.is_file():
                    with item.open("rb") as f:
                        tar.addfile(tarinfo, f)
                else:
                    tar.addfile(tarinfo)

    return {
        "status": "packaged",
        "bundle_dir": str(bundle_dir),
        "archive_path": str(archive_path),
        "artifact_count": len(unique_rels),
        "archive_sha256": _sha256_file(archive_path),
        "manifest": manifest,
    }


def verify_rc_package(bundle_dir: Path) -> dict[str, object]:
    sums_path = bundle_dir / "SHA256SUMS"
    manifest_path = bundle_dir / "MANIFEST.json"
    if not sums_path.is_file() or not manifest_path.is_file():
        raise FileNotFoundError("RC bundle missing SHA256SUMS or MANIFEST.json.")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("sha256sums_digest") != _sha256_file(sums_path):
        raise ValueError("RC bundle SHA256SUMS digest mismatch against MANIFEST.json.")

    verified_files = 0
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        expected_hash, rel_str = line.split("  ", 1)
        rel = Path(rel_str)
        if _is_prohibited(rel):
            raise ValueError(f"Prohibited artifact present in RC bundle: {rel_str}")
        target = bundle_dir / rel
        if not target.is_file():
            raise FileNotFoundError(f"Missing manifest artifact: {rel_str}")
        actual = _sha256_file(target)
        if actual != expected_hash:
            raise ValueError(f"Checksum mismatch for {rel_str}: {actual} != {expected_hash}")
        verified_files += 1

    if verified_files != manifest.get("artifact_count"):
        expected_cnt = manifest.get("artifact_count")
        raise ValueError(
            f"Verified file count ({verified_files}) != manifest count ({expected_cnt})"
        )

    return {
        "status": "verified",
        "bundle_dir": str(bundle_dir),
        "verified_files": verified_files,
        "alembic_head": manifest.get("alembic_head"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build or verify LabSense RC deployment package.")
    parser.add_argument("--tag", default="07c-rc1")
    parser.add_argument("--output-dir", default=str(REPO_ROOT / "dist"))
    parser.add_argument("--verify", default=None, help="Verify an existing unpacked RC directory.")
    args = parser.parse_args(argv)

    if args.verify:
        result = verify_rc_package(Path(args.verify))
    else:
        result = build_rc_package(tag=args.tag, output_dir=Path(args.output_dir))
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
