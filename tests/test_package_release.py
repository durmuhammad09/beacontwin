"""
Release archives must never contain secrets, backups, logs or prototypes.
"""

import tarfile
import zipfile

import pytest

from scripts.package_release import INCLUDE, PROJECT_ROOT, PackagingError, build, is_forbidden


SECRET = "Zk3p9QvL0wX2mN8rT5yB7cD1fG4hJ6kA"


@pytest.mark.parametrize(
    "path, forbidden",
    [
        (".env", True),
        (".env.production", True),
        (".env.example", False),
        ("core/__pycache__/risk.cpython-314.pyc", True),
        ("backups/20261015/users.json", True),
        ("backups/backup_1.json.gz.enc", True),
        ("logs/app.log", True),
        ("core/debug.log", True),
        ("archive/v1_7/main.py", True),
        ("certs/server.key", True),
        ("local.sqlite3", True),
        ("core/risk.py", False),
        ("migrations/versions/0001_multi_tenant_schema.py", False),
    ],
)
def test_is_forbidden(path, forbidden):
    assert is_forbidden(path) is forbidden


def _fake_project(root):
    (root / "core" / "__pycache__").mkdir(parents=True)
    (root / "backups" / "old").mkdir(parents=True)
    (root / "logs").mkdir()
    (root / "archive").mkdir()

    (root / "main.py").write_text('VERSION = "9.9.9"\n')
    (root / "core" / "risk.py").write_text("RISK = 1\n")
    (root / "core" / "__pycache__" / "risk.pyc").write_bytes(b"\x00")
    (root / "core" / "debug.log").write_text("log")
    (root / ".env").write_text(f"JWT_SECRET_KEY={SECRET}\nDATABASE_URL=postgresql://u:dbpassword123@h/db\n")
    (root / ".env.example").write_text("JWT_SECRET_KEY=CHANGE_ME_TO_A_LONG_RANDOM_STRING\n")
    (root / "backups" / "old" / "users.json").write_text("[]")
    (root / "logs" / "app.log").write_text("log")
    (root / "archive" / "old.py").write_text("print('old')")


def _names(path):
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as archive:
            return set(archive.namelist())

    with tarfile.open(path) as archive:
        return {m.name for m in archive.getmembers()}


def test_build_excludes_sensitive_files(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    _fake_project(root)

    paths = build(root, tmp_path / "dist")

    assert [p.name for p in paths] == [
        "supply-chain-digital-twin-9.9.9.zip",
        "supply-chain-digital-twin-9.9.9.tar.gz",
    ]

    expected = {
        "supply-chain-digital-twin-9.9.9/main.py",
        "supply-chain-digital-twin-9.9.9/core/risk.py",
        "supply-chain-digital-twin-9.9.9/.env.example",
    }

    for path in paths:
        assert _names(path) == expected


def test_build_rejects_leaked_secret(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    _fake_project(root)
    (root / "core" / "config.py").write_text(f'KEY = "{SECRET}"\n')

    with pytest.raises(PackagingError, match="secret value"):
        build(root, tmp_path / "dist")

    # Neither archive is left behind.
    assert not list((tmp_path / "dist").iterdir())


def test_placeholders_and_default_passwords_do_not_block_release(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    _fake_project(root)
    # A fresh .env copied from .env.example, using the common local password.
    (root / ".env").write_text(
        "JWT_SECRET_KEY=CHANGE_ME_TO_A_LONG_RANDOM_STRING\n"
        "BACKUP_ENCRYPTION_KEY=CHANGE_ME\n"
        "DATABASE_URL=postgresql://postgres:postgres@localhost/db\n"
    )
    (root / "README.md").write_text("Set BACKUP_ENCRYPTION_KEY=CHANGE_ME; image postgres:16 user postgres\n")
    (root / ".env.example").write_text("BACKUP_ENCRYPTION_KEY=CHANGE_ME_TO_A_LONG_RANDOM_STRING\n")

    assert len(build(root, tmp_path / "dist")) == 2


def test_build_rejects_leaked_database_password(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    _fake_project(root)
    (root / "core" / "settings.py").write_text('URL = "postgresql://u:dbpassword123@h/db"\n')

    with pytest.raises(PackagingError):
        build(root, tmp_path / "dist")


@pytest.mark.parametrize(
    "path, forbidden",
    [
        ("web/node_modules/next/package.json", True),
        ("web/.next/server/app/page.js", True),
        ("web/.env.local", True),
        ("web/.env.example", False),
        ("web/package.json", False),
        ("web/package-lock.json", False),
        ("web/app/page.tsx", False),
        ("web/tsconfig.tsbuildinfo", True),
        ("infra/terraform/aws/terraform.tfvars", True),
        ("infra/terraform/aws/terraform.tfvars.example", False),
        ("infra/terraform/aws/terraform.tfstate", True),
        ("infra/terraform/aws/terraform.tfstate.backup", True),
        ("infra/terraform/aws/.terraform/providers/aws.exe", True),
        ("infra/terraform/aws/main.tf", False),
    ],
)
def test_web_build_artifacts_are_excluded(path, forbidden):
    assert is_forbidden(path) is forbidden


def test_every_app_package_and_entry_point_is_released():
    # A new top-level package or app missing from INCLUDE ships a release that cannot start.
    packages = {p.name for p in PROJECT_ROOT.iterdir() if p.is_dir() and (p / "__init__.py").exists()} - {"tests"}
    apps = {p.name for p in PROJECT_ROOT.glob("*_app.py")} | {"main.py", "worker.py"}

    assert packages | apps <= set(INCLUDE)


def test_build_ships_web_source_but_never_node_modules_or_build_output(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    _fake_project(root)

    (root / "web" / "app").mkdir(parents=True)
    (root / "web" / "node_modules" / "next").mkdir(parents=True)
    (root / "web" / ".next" / "server").mkdir(parents=True)
    (root / "web" / "package.json").write_text("{}")
    (root / "web" / "app" / "page.tsx").write_text("export default function P() { return null }\n")
    (root / "web" / ".env.example").write_text("API_BASE_URL=http://localhost:8000\n")
    (root / "web" / ".env.local").write_text("API_BASE_URL=http://secret-internal-host\n")
    (root / "web" / "node_modules" / "next" / "index.js").write_text("module.exports = {}\n")
    (root / "web" / ".next" / "server" / "page.js").write_text("compiled\n")

    for path in build(root, tmp_path / "dist"):
        names = _names(path)
        assert "supply-chain-digital-twin-9.9.9/web/package.json" in names
        assert "supply-chain-digital-twin-9.9.9/web/app/page.tsx" in names
        assert "supply-chain-digital-twin-9.9.9/web/.env.example" in names
        assert not any("node_modules" in n or "/.next/" in n or n.endswith("web/.env.local") for n in names)
