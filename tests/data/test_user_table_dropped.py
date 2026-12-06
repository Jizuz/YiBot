"""删除完整性：身份域下线后，YiBot 不再持有用户表的任何引用
（task 9.5 / 9.7 / 9.10）。

剥离后 `chatte.user` 由用户中心接管——本仓：

- 不再有 `User` 模型与 `user_repository`（ORM 元数据里无 `user` 表）；
- alembic 版本链自新 0001 起算，**无任何版本引用 user 表**；
- `alembic/env.py` 不再导入 `User` 模型；
- 测试夹具不再建 `user` 表。
"""

import pathlib

import pytest


REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _read(path: str) -> str:
    return (REPO_ROOT / path).read_text(encoding="utf-8")


def test_user_model_and_repository_removed():
    """`User` 模型与 `user_repository` 已删除（文件不存在）。"""
    assert not (REPO_ROOT / "data/mysql/models/user.py").exists()
    assert not (REPO_ROOT / "data/mysql/user_repository.py").exists()


def test_orm_metadata_has_no_user_table():
    """ORM 元数据不含 user 表（应用启动不再建/依赖它）。"""
    from data.mysql.conn import Base
    import data.mysql.models.session  # noqa: F401

    assert "user" not in Base.metadata.tables
    assert sorted(Base.metadata.tables) == ["session", "session_message"]


def test_alembic_env_does_not_import_user_model():
    """alembic/env.py 不再导入 User 模型。"""
    source = _read("alembic/env.py")
    assert "models.user" not in source
    assert "import User" not in source


def test_alembic_chain_starts_at_new_baseline_without_user_table():
    """版本链自新 0001 起算，且无任何版本引用 user 表。"""
    versions = sorted((REPO_ROOT / "alembic/versions").glob("*.py"))
    assert versions, "版本目录不得为空"
    revisions = []
    for path in versions:
        source = path.read_text(encoding="utf-8")
        assert "user" not in source.replace("user_id", "").replace("user_", "") or \
            '"user"' not in source, f"{path.name} 不得引用 user 表"
        assert 'revision = "0001_baseline_session"' in source or "down_revision = None" in source
        for line in source.splitlines():
            if line.startswith("revision = "):
                revisions.append(line.split("=", 1)[1].strip().strip('"'))
    assert revisions, "须能解析出版本号"
    assert all(r.startswith("0001") for r in revisions), "新链从 0001 起算"


def test_no_test_fixture_builds_user_table():
    """测试夹具不再建 user 表（`User.__table__` 引用归零）。"""
    offenders = []
    for path in (REPO_ROOT / "tests").rglob("*.py"):
        if path.resolve() == pathlib.Path(__file__).resolve():
            continue  # 本文件自带断言字面量
        source = path.read_text(encoding="utf-8")
        if "User.__table__" in source or "models.user" in source:
            offenders.append(str(path.relative_to(REPO_ROOT)))
    assert offenders == [], f"仍引用 user 表的测试文件：{offenders}"


def test_layering_check_still_passes():
    """依赖方向不因删除而破（api → orchestration → model/tools → data）。"""
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, "scripts/check_layering.py"],
        cwd=REPO_ROOT, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
