"""知识库管理员标记的授予 / 撤销（OpenSpec 变更 add-kb-admin-scope）。

为什么需要这个脚本：RAG 引擎的知识库管理面要求调用方令牌携带
``kb:*:write`` scope（网关把令牌 scopes 原样注入 ``X-User-Scopes``），
而该 scope 由用户中心在签发令牌时按**知识库管理员标记**给出。
标记是「谁能管知识库」的唯一入口，必须可显式授予与撤销。

注意 scope 在令牌签发时固化：授予后需**重新登录**（或等 access 过期）才生效；
撤销同理，已签发的令牌仍持有写 scope 直到过期（access TTL 默认 30 分钟）。

用法：
  .venv/bin/python scripts/set_kb_admin.py --list
  .venv/bin/python scripts/set_kb_admin.py --grant 13813799001
  .venv/bin/python scripts/set_kb_admin.py --revoke 13813799001
"""

import argparse
import logging
import sys
from pathlib import Path

# 以脚本方式直接运行时把仓库根加入 sys.path（`python scripts/x.py` 只把 scripts/ 入路径）
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.mysql.conn import SessionLocal
from data.mysql.models.user import User

logger = logging.getLogger("yibot.scripts.kb_admin")


def list_users(db) -> None:
    rows = (
        db.query(User)
        .filter(User.is_delete == 0)
        .order_by(User.id)
        .all()
    )
    logger.info("id\tmobile\tname\tkb_admin")
    for user in rows:
        logger.info(
            "%s\t%s\t%s\t%s",
            user.id,
            user.mobile,
            user.name or "-",
            int(user.kb_admin or 0),
        )


def set_flag(db, mobile: str, flag: int) -> bool:
    user = db.query(User).filter(User.mobile == mobile, User.is_delete == 0).one_or_none()
    if user is None:
        logger.error("用户不存在: %s", mobile)
        return False
    user.kb_admin = flag
    db.commit()
    logger.info("已更新 kb_admin=%s: mobile=%s uid=%s", flag, mobile, user.id)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="知识库管理员标记管理")
    parser.add_argument("--list", action="store_true", help="列出用户与标记状态")
    parser.add_argument("--grant", metavar="MOBILE", help="授予知识库管理员标记")
    parser.add_argument("--revoke", metavar="MOBILE", help="撤销知识库管理员标记")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        if args.grant:
            return 0 if set_flag(db, args.grant, 1) else 1
        if args.revoke:
            return 0 if set_flag(db, args.revoke, 0) else 1
        list_users(db)
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    raise SystemExit(main())
