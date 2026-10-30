"""
Build a clean release archive (zip + tar.gz) in dist/.

Only allowlisted paths are packaged. Secrets, backups, logs,
caches, local databases and old prototypes are excluded, and the
finished archives are re-scanned: the build fails if any forbidden
file is present or if any secret value from the local .env appears
in a packaged file.

Usage:
    py scripts/package_release.py                 # dist/supply-chain-digital-twin-<version>.{zip,tar.gz}
    py scripts/package_release.py --include-tests
"""

import argparse
import fnmatch
import os
import re
import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath


PROJECT_ROOT = Path(__file__).resolve().parent.parent
NAME = "supply-chain-digital-twin"

# Top-level paths that make up a release.
INCLUDE = [
    "ai",
    "api",
    "billing",
    "core",
    "dashboard",
    "database",
    "docs",  # 3.3: security / operations documents
    "infra",  # 3.3: Terraform (*.tfvars and state are excluded below)
    "integrations",
    "migrations",
    "observability",
    "scripts",
    "security",
    "signals",
    "web",  # 3.11: Next.js frontend (source only: node_modules / .next are excluded below)
    "main.py",
    "streamlit_app.py",
    "supplier_portal_app.py",
    ".streamlit",  # 3.2: config.toml turns Streamlit's usage statistics off
    "worker.py",
    "health_check.py",
    "alembic.ini",
    "requirements.txt",
    "requirements.lock",  # 3.12: exact versions with hashes (the Dockerfile installs from it)
    "pyproject.toml",
    "Dockerfile",
    "docker-compose.yml",
    ".dockerignore",
    ".env.example",
    "README.md",
    "SECURITY.md",
]

TEST_PATHS = ["tests", "pytest.ini", "requirements-dev.txt", "requirements-dev.lock"]

# Any path component or file name matching these is never packaged.
FORBIDDEN_DIRS = {
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    "archive",
    "backups",
    "logs",
    "dist",
    ".git",
    ".venv",
    "venv",
    "node_modules",  # 3.11: web/ dependencies are restored with `npm ci`
    ".next",  # 3.11: web/ build output
    "coverage",
    ".terraform",  # provider plugins and local state
}

FORBIDDEN_FILES = [
    ".env",
    ".env.*",
    "*.pyc",
    "*.pyo",
    "*.log",
    "*.enc",
    "*.scdtbk",
    "*.partial",
    "*.jsonl",
    "*.db",
    "*.sqlite3",
    "*.pem",
    "*.key",
    "*.tsbuildinfo",
    "*.tfvars",  # real Terraform values; terraform.tfvars.example is shipped
    "*.tfstate",
    "*.tfstate.*",
]

ALLOWED_FILES = {".env.example"}

# .env keys whose values must never appear inside the package.
SECRET_ENV_KEYS = ("JWT_SECRET_KEY", "BACKUP_ENCRYPTION_KEY", "POSTGRES_PASSWORD", "DATABASE_URL")

# Not secrets: placeholders and well-known defaults that legitimately appear
# in docs and compose files. Scanning for them would block every release.
NOT_SECRET = {"postgres", "password", "admin", "root", "changeme", "secret"}


def _is_placeholder(value: str) -> bool:
    return value.upper().startswith("CHANGE_ME") or value.lower() in NOT_SECRET


class PackagingError(RuntimeError):
    pass


def is_forbidden(relative: str) -> bool:
    parts = PurePosixPath(relative.replace("\\", "/")).parts

    if any(part in FORBIDDEN_DIRS for part in parts[:-1]):
        return True

    name = parts[-1] if parts else ""

    if name in ALLOWED_FILES:
        return False

    return name in FORBIDDEN_DIRS or any(fnmatch.fnmatch(name, pattern) for pattern in FORBIDDEN_FILES)


def _walk(directory: Path):
    """Every file below `directory`, without descending into forbidden directories (web/node_modules has tens of thousands)."""

    for current, dirs, names in os.walk(directory):
        dirs[:] = [d for d in dirs if d not in FORBIDDEN_DIRS]

        for name in names:
            yield Path(current) / name


def collect_files(root: Path, include_tests: bool = False) -> list:
    entries = INCLUDE + (TEST_PATHS if include_tests else [])
    files = []

    for entry in entries:
        path = root / entry

        if path.is_file():
            candidates = [path]
        elif path.is_dir():
            candidates = sorted(_walk(path))
        else:
            continue

        for file in candidates:
            relative = file.relative_to(root).as_posix()

            if not is_forbidden(relative):
                files.append(relative)

    return files


def local_secret_values(root: Path) -> list:
    """
    Secret values from the developer's .env (never the example file).
    For DATABASE_URL only the password part is checked.
    """

    env = root / ".env"

    if not env.exists():
        return []

    values = []

    for line in env.read_text(encoding="utf-8", errors="ignore").splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue

        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")

        if key not in SECRET_ENV_KEYS or not value:
            continue

        if key == "DATABASE_URL":
            match = re.search(r"://[^:/@]+:([^@]+)@", value)
            value = match.group(1) if match else ""

        if len(value) >= 8 and not _is_placeholder(value):
            values.append(value)

    return values


def _version(root: Path) -> str:
    match = re.search(r'^VERSION\s*=\s*"([^"]+)"', (root / "main.py").read_text(encoding="utf-8"), re.M)
    return match.group(1) if match else "0.0.0"


def verify_archive(path: Path, secrets: list) -> None:
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as archive:
            items = [(n, archive.read(n)) for n in archive.namelist() if not n.endswith("/")]
    else:
        with tarfile.open(path) as archive:
            items = [
                (m.name, archive.extractfile(m).read())
                for m in archive.getmembers()
                if m.isfile()
            ]

    problems = []

    for name, data in items:
        inner = name.split("/", 1)[1] if "/" in name else name

        if is_forbidden(inner):
            problems.append(f"forbidden file packaged: {name}")

        for secret in secrets:
            if secret.encode() in data:
                problems.append(f"secret value from .env found in {name}")

    if problems:
        raise PackagingError("Release rejected:\n  " + "\n  ".join(problems))


def build(root: Path = PROJECT_ROOT, out_dir: Path = None, include_tests: bool = False) -> list:
    out_dir = out_dir or root / "dist"
    out_dir.mkdir(parents=True, exist_ok=True)

    prefix = f"{NAME}-{_version(root)}"
    files = collect_files(root, include_tests)
    secrets = local_secret_values(root)

    if not files:
        raise PackagingError("Nothing to package.")

    zip_path = out_dir / f"{prefix}.zip"
    tar_path = out_dir / f"{prefix}.tar.gz"

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for relative in files:
            archive.write(root / relative, f"{prefix}/{relative}")

    with tarfile.open(tar_path, "w:gz") as archive:
        for relative in files:
            archive.add(root / relative, arcname=f"{prefix}/{relative}", recursive=False)

    try:
        for path in (zip_path, tar_path):
            verify_archive(path, secrets)
    except PackagingError:
        # Never leave a rejected archive lying around in dist/.
        for path in (zip_path, tar_path):
            path.unlink(missing_ok=True)
        raise

    return [zip_path, tar_path]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build a clean release archive.")
    parser.add_argument("--include-tests", action="store_true")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        paths = build(PROJECT_ROOT, args.out, args.include_tests)
    except PackagingError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    for path in paths:
        print(f"Built {path} ({path.stat().st_size / 1024:,.0f} KB)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
