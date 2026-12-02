"""知识库管理员标记加列脚本（OpenSpec 变更 add-kb-admin-scope）。

用途：为 ``user`` 表增加 ``kb_admin`` 列（默认 0），使用户中心能为
「知识库管理员」签发带 ``kb:*:write`` 的 access 令牌。

为什么不用 Alembic：本仓库的迁移链上 ``0002_drop_password`` 处于「备而不发」
状态（其文件头写明需独立变更窗口评审），追加 down_revision=0002 的新版本会让
一次常规 upgrade 连带执行删列迁移——风险不可接受。故沿用仓库既有的
「受控一次性脚本」做法（与 ``migrate_dedup_mobile.py`` / ``migrate_hash_pwd_report.py`` 同族）。

幂等：列已存在时直接跳过，可重复执行。

用法：
  .venv/bin/python scripts/migrate_kb_admin.py            # 加列
  .venv/bin/python scripts/migrate_kb_admin.py --check    # 只看状态
"""

import argparse
import logging
import sys
from pathlib import Path

# 以脚本方式直接运行时把仓库根加入 sys.path（`python scripts/x.py` 只把 scripts/ 入路径）
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import inspect, text

from data.mysql.conn import SessionLocal

logger = logging.getLogger("yibot.scripts.kb_admin")

TABLE = "user"
COLUMN = "kb_admin"
DDL = (
    f"ALTER TABLE `{TABLE}` ADD COLUMN `{COLUMN}` tinyint DEFAULT 0 "
    f"COMMENT '是否为知识库管理员（可管理知识库内容）'"
)


def column_exists(db) -> bool:
    return COLUMN in {c["name"] for c in inspect(db.get_bind()).get_columns(TABLE)}


def main() -> int:
    parser = argparse.ArgumentParser(description="为 user 表加 kb_admin 列")
    parser.add_argument("--check", action="store_true", help="只检查，不执行")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        exists = column_exists(db)
        if exists:
            logger.info("column exists, skip: %s.%s", TABLE, COLUMN)
            return 0
        if args.check:
            logger.info("column missing (would add): %s.%s", TABLE, COLUMN)
            return 1
        db.execute(text(DDL))
        db.commit()
        logger.info("column added: %s.%s", TABLE, COLUMN)
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())
