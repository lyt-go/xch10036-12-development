"""管养权移交与在途发布授权领域服务。

业务背景
--------
评估报告的发布可能在管养权移交前已经受理、但审核结果尚未返回（在途发布）。
本服务新增「管养权移交记录」作为授权凭据，让归档员能够：

1. 核对这份报告的**发布主体**（谁发出/确认了发布，历史确认者只增不改）；
2. 核对桥梁当前的**归档权限**（移交后哪一单位仍可办结归档）；
3. 对**发布资格**与**归档资格**分别查证；
4. 报告审核结果落到归档待办（report_generate.status == "已发布"）后，
   查清当前仍可办结该报告的单位；
5. 登记移交时发现原单位在途办理，自动登记「同一份报告两次办理」冲突，
   并在报告授权视图中给出还需要谁确认；
6. 发布申请断线重试凭幂等键/申请号查回**原办理去向**与**原发布回执**，
   绝不生成第二份回执；
7. 授权调整严格限定在移交记录指定的桥梁范围内，其他桥梁的待归档项不变。

存储复用 ``app.store`` 的 sqlite 数据库文件，新增 ``ho_`` 前缀的表；
在通用资源动作事务内被钩子调用时，复用 store 的活动连接以保证原子提交。
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing, contextmanager
from datetime import datetime
from typing import Any, Iterator

from app.store import store

CAPABILITY_PUBLISH = "publish"
CAPABILITY_ARCHIVE = "archive"
CAPABILITY_LABELS = {
    CAPABILITY_PUBLISH: "发布资格",
    CAPABILITY_ARCHIVE: "归档资格",
}
CAPABILITIES = [CAPABILITY_PUBLISH, CAPABILITY_ARCHIVE]

HANDOVER_DONE = "交接完成"
HANDOVER_REGISTERED = "已登记"

APP_ACCEPTED = "已受理"      # 发布申请已受理，审核结果尚未返回（在途）
APP_INTERRUPTED = "已中断"   # 发出后断线（interrupted 标记 + 状态仍可重试）
APP_RETURNED = "已返回"      # 原办理链路已返回结果

CONFLICT_OPEN = "未解决"
CONFLICT_RESOLVED = "已解决"

CRED_VALID = "有效"
CRED_SUPERSEDED = "已失效"

ROUTE_CODE = "EVAL_REPORT_PUBLISH_REVIEW"
ROUTE_NAME = "评估报告发布审核办理链"


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(store.path), timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


class HandoverService:
    """管养单位、移交记录、授权凭据、发布申请、冲突与归档待办的统一领域服务。"""

    def __init__(self) -> None:
        # 建表必须在任何业务事务之外完成：本单例在模块导入时创建，
        # 此时通用资源动作事务尚未开启。
        with closing(_connect()) as db, db:
            self._init_tables(db)
        # 历史种子报告中已确认发布的报告，补登发布者台账，保证移交后仍可查。
        self.backfill_seed_publishers()

    # ------------------------------------------------------------------
    # 存储基础
    # ------------------------------------------------------------------
    @staticmethod
    def _init_tables(db: sqlite3.Connection) -> None:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS ho_units (
                code TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT '管养单位',
                contact TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ho_handovers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                handover_no TEXT UNIQUE NOT NULL,
                bridge TEXT NOT NULL,
                bridges TEXT NOT NULL,
                from_unit TEXT NOT NULL,
                to_unit TEXT NOT NULL,
                publish_unit TEXT NOT NULL DEFAULT '',
                archive_unit TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '管养权移交记录',
                status TEXT NOT NULL,
                scope_note TEXT NOT NULL DEFAULT '',
                remark TEXT NOT NULL DEFAULT '',
                conflict_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                completed_at TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS ho_credentials (
                unit_code TEXT NOT NULL,
                bridge TEXT NOT NULL,
                capability TEXT NOT NULL,
                status TEXT NOT NULL,
                source TEXT NOT NULL,
                handover_no TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (unit_code, bridge, capability)
            );
            CREATE TABLE IF NOT EXISTS ho_report_publishers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                report_id INTEGER NOT NULL,
                report_no TEXT NOT NULL DEFAULT '',
                unit_code TEXT NOT NULL,
                unit_name TEXT NOT NULL,
                publisher_name TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL,
                application_no TEXT NOT NULL DEFAULT '',
                confirmed_at TEXT NOT NULL,
                UNIQUE (report_id, unit_code, source, application_no)
            );
            CREATE TABLE IF NOT EXISTS ho_publish_applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                application_no TEXT UNIQUE NOT NULL,
                idempotency_key TEXT UNIQUE,
                report_id INTEGER NOT NULL,
                report_no TEXT NOT NULL,
                bridge TEXT NOT NULL,
                unit_code TEXT NOT NULL,
                unit_name TEXT NOT NULL,
                eligibility_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL,
                interrupted INTEGER NOT NULL DEFAULT 0,
                route_code TEXT NOT NULL,
                route_name TEXT NOT NULL,
                route_to TEXT NOT NULL,
                route_json TEXT NOT NULL DEFAULT '{}',
                receipt_no TEXT UNIQUE,
                receipt_json TEXT NOT NULL DEFAULT '{}',
                retry_count INTEGER NOT NULL DEFAULT 0,
                remark TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                returned_at TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS ho_conflicts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conflict_no TEXT UNIQUE NOT NULL,
                report_id INTEGER NOT NULL,
                report_no TEXT NOT NULL DEFAULT '',
                bridge TEXT NOT NULL,
                handover_id INTEGER,
                handover_no TEXT NOT NULL DEFAULT '',
                application_id INTEGER,
                application_no TEXT NOT NULL DEFAULT '',
                kind TEXT NOT NULL DEFAULT '在途办理冲突',
                status TEXT NOT NULL,
                parties_json TEXT NOT NULL DEFAULT '{}',
                detail TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                resolved_at TEXT NOT NULL DEFAULT '',
                resolve_remark TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS ho_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_type TEXT NOT NULL,
                entity_id INTEGER,
                event_type TEXT NOT NULL,
                actor_unit TEXT NOT NULL DEFAULT '',
                detail TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            """
        )

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        """写库连接：通用动作事务内复用 store 的活动连接，否则自开事务。

        表结构只在 ``__init__`` 建一次；这里绝不执行 DDL，避免
        ``executescript`` 隐式提交掉 store 尚未完成的事务。
        """
        active = store.active.get()
        if active is not None:
            db = active[0]
            # store 自身只用 row[0] 取 records，切换为 Row 工厂不影响它；
            # 本服务需要按列名读取 ho_ 表。
            db.row_factory = sqlite3.Row
            yield db
            return
        conn = _connect()
        try:
            with closing(conn) as db, db:
                yield db
        finally:
            conn.close()

    def _add_event(
        self,
        db: sqlite3.Connection,
        entity_type: str,
        entity_id: int | None,
        event_type: str,
        *,
        actor_unit: str = "",
        detail: str = "",
    ) -> None:
        db.execute(
            "INSERT INTO ho_events (entity_type, entity_id, event_type, actor_unit, detail, created_at)"
            " VALUES (?,?,?,?,?,?)",
            (entity_type, entity_id, event_type, actor_unit, detail, _now()),
        )

    @staticmethod
    def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    # ------------------------------------------------------------------
    # 管养单位
    # ------------------------------------------------------------------
    def register_unit(
        self,
        code: str,
        name: str | None = None,
        *,
        bridges: list[str] | None = None,
        capabilities: list[str] | None = None,
        contact: str | None = None,
    ) -> dict[str, Any]:
        """登记管养单位；已存在同编号/同名称单位时幂等返回。

        可顺带把指定桥梁的发布/归档凭据授予该单位（只处理指定桥梁）。
        """
        code = str(code or "").strip()
        if not code:
            raise ValueError("管养单位编号不能为空")
        name = (name or code).strip()
        with self._db() as db:
            row = db.execute("SELECT * FROM ho_units WHERE code=?", (code,)).fetchone()
            if row is None:
                row = db.execute("SELECT * FROM ho_units WHERE name=?", (name,)).fetchone()
            if row is not None:
                unit = dict(row)
                if row["code"] != code and code:
                    # 允许用名称查到后以新编号别名登记
                    db.execute("UPDATE ho_units SET code=?, name=? WHERE code=?",
                               (code, name, row["code"]))
                    unit["code"] = code
                    unit["name"] = name
            else:
                db.execute(
                    "INSERT INTO ho_units (code, name, kind, contact, created_at)"
                    " VALUES (?,?, '管养单位', ?, ?)",
                    (code, name, contact or "", _now()),
                )
                unit = {"code": code, "name": name, "kind": "管养单位",
                        "contact": contact or "", "created_at": _now()}
            for bridge in bridges or []:
                for capability in capabilities or CAPABILITIES:
                    if capability not in CAPABILITIES:
                        continue
                    db.execute(
                        "INSERT INTO ho_credentials (unit_code, bridge, capability, status, source,"
                        " handover_no, updated_at) VALUES (?,?,?,?, 'unit_grant', '', ?)"
                        " ON CONFLICT(unit_code, bridge, capability) DO UPDATE SET"
                        " status=excluded.status, source=excluded.source, updated_at=excluded.updated_at",
                        (code, bridge, capability, CRED_VALID, _now()),
                    )
            self._add_event(db, "unit", unit.get("id"), "register_unit",
                            actor_unit=code, detail=f"登记管养单位 {name}")
        return self.resolve_unit(code) or unit

    def list_units(self) -> list[dict[str, Any]]:
        with closing(_connect()) as db:
            rows = db.execute(
                "SELECT * FROM ho_units ORDER BY created_at, code").fetchall()
            units = [dict(r) for r in rows]
            for unit in units:
                unit["credentials"] = self._credentials_of(db, unit["code"])
        return units

    def resolve_unit(self, ref: str | dict[str, Any] | None) -> dict[str, Any] | None:
        """按编号或名称解析单位；未登记时回退到桥梁档案中的管养单位。"""
        if ref is None:
            return None
        if isinstance(ref, dict):
            code = str(ref.get("code") or ref.get("unit") or "").strip()
            name = str(ref.get("name") or ref.get("unit_name") or code).strip()
            if not code:
                code = name
            ref = code
        ref = str(ref).strip()
        if not ref:
            return None
        with closing(_connect()) as db:
            row = db.execute("SELECT * FROM ho_units WHERE code=? OR name=?", (ref, ref)).fetchone()
            if row is not None:
                return dict(row)
            bridge_row = db.execute(
                "SELECT 1 FROM modules WHERE name='bridge_register'"
            ).fetchone()
        # 桥梁档案里的管养单位名称（如「广东省管养局」）即便未单独登记也可作为主体引用
        for b_row in store.rows("bridge_register"):
            if b_row.get("管养单位") == ref:
                return {"code": ref, "name": ref, "kind": "桥梁档案管养单位",
                        "contact": "", "created_at": "", "persisted": False}
        return {"code": ref, "name": ref, "kind": "管养单位", "contact": "",
                "created_at": "", "persisted": False}

    @staticmethod
    def _credentials_of(db: sqlite3.Connection, unit_code: str) -> list[dict[str, Any]]:
        rows = db.execute(
            "SELECT unit_code, bridge, capability, status, source, handover_no, updated_at"
            " FROM ho_credentials WHERE unit_code=? ORDER BY bridge, capability",
            (unit_code,),
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # 桥梁与权限链
    # ------------------------------------------------------------------
    def find_bridge(self, bridge_ref: str | None) -> dict[str, Any] | None:
        if not bridge_ref:
            return None
        ref = str(bridge_ref).strip()
        for row in store.rows("bridge_register"):
            if row.get("桥梁名称") == ref or row.get("桥梁编号") == ref:
                return row
        return None

    def _canonical_bridge(self, bridge_ref: str) -> str:
        bridge = self.find_bridge(bridge_ref)
        return str(bridge["桥梁名称"]) if bridge else str(bridge_ref).strip()

    def list_handovers(self, *, bridge: str | None = None, unit: str | None = None,
                       status: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM ho_handovers WHERE 1=1"
        params: list[Any] = []
        if status:
            sql += " AND status=?"
            params.append(status)
        if unit:
            sql += " AND (from_unit=? OR to_unit=? OR publish_unit=? OR archive_unit=?)"
            params.extend([unit, unit, unit, unit])
        sql += " ORDER BY id"
        with closing(_connect()) as db:
            rows = db.execute(sql, params).fetchall()
            records = []
            for row in rows:
                item = dict(row)
                item["bridges"] = json.loads(item.get("bridges") or "[]")
                if bridge and self._canonical_bridge(bridge) not in item["bridges"] \
                        and str(bridge) not in item["bridges"]:
                    continue
                item["from_unit_view"] = self.resolve_unit(item["from_unit"])
                item["to_unit_view"] = self.resolve_unit(item["to_unit"])
                records.append(item)
        return records

    def get_handover(self, handover_id: int) -> dict[str, Any] | None:
        with closing(_connect()) as db:
            row = db.execute("SELECT * FROM ho_handovers WHERE id=?", (handover_id,)).fetchone()
            if row is None:
                return None
            item = dict(row)
        item["bridges"] = json.loads(item.get("bridges") or "[]")
        item["from_unit_view"] = self.resolve_unit(item["from_unit"])
        item["to_unit_view"] = self.resolve_unit(item["to_unit"])
        item["verification"] = self.handover_verification(item)
        return item

    def _capability_unit(self, bridge_name: str, capability: str) -> dict[str, Any]:
        """按移交链计算某能力当前的归属单位（发布/归档可由移交记录分别指定）。"""
        bridge_row = self.find_bridge(bridge_name)
        baseline = str(bridge_row.get("管养单位", "")).strip() if bridge_row else ""
        current_ref = baseline or bridge_name
        latest_no = ""
        for h in self.list_handovers(bridge=bridge_name, status=HANDOVER_DONE):
            if capability == CAPABILITY_PUBLISH:
                target = h.get("publish_unit") or h["to_unit"]
            else:
                target = h.get("archive_unit") or h["to_unit"]
            if target:
                current_ref = target
                latest_no = h["handover_no"]
        unit = self.resolve_unit(current_ref) or {"code": current_ref, "name": current_ref}
        unit["authority_source"] = latest_no or "bridge_register.管养单位"
        return unit

    def authority_chain(self, bridge: str) -> dict[str, Any]:
        """返回桥梁当前的发布/归档归属与完整移交链。"""
        canonical = self._canonical_bridge(bridge)
        bridge_row = self.find_bridge(canonical)
        chain: list[dict[str, Any]] = []
        baseline = str(bridge_row.get("管养单位", "")).strip() if bridge_row else ""
        baseline_unit = self.resolve_unit(baseline) if baseline else {
            "code": canonical, "name": "未明确管养单位"}
        chain.append({
            "stage": "bridge_seed",
            "source": "bridge_register.管养单位",
            "unit": baseline_unit,
        })
        for h in self.list_handovers(bridge=canonical):
            chain.append({
                "stage": "handover",
                "handover_id": h["id"],
                "handover_no": h["handover_no"],
                "status": h["status"],
                "bridge_scope": h["bridges"],
                "from_unit": self.resolve_unit(h["from_unit"]),
                "to_unit": self.resolve_unit(h["to_unit"]),
                "publish_unit": self.resolve_unit(h.get("publish_unit") or h["to_unit"]),
                "archive_unit": self.resolve_unit(h.get("archive_unit") or h["to_unit"]),
            })
        return {
            "bridge": canonical,
            "bridge_id": bridge_row["id"] if bridge_row else None,
            "publish_unit": self._capability_unit(canonical, CAPABILITY_PUBLISH),
            "archive_unit": self._capability_unit(canonical, CAPABILITY_ARCHIVE),
            "chain": chain,
        }

    def check_eligibility(self, unit_ref: str, bridge: str, capability: str) -> dict[str, Any]:
        """单独查证某单位对指定桥梁的某一项资格（publish / archive）。"""
        if capability not in CAPABILITIES:
            raise ValueError(f"未知资格类型：{capability}")
        canonical = self._canonical_bridge(bridge)
        unit = self.resolve_unit(unit_ref) or {"code": str(unit_ref), "name": str(unit_ref)}
        authority = self.authority_chain(canonical)
        current = authority["publish_unit"] if capability == CAPABILITY_PUBLISH \
            else authority["archive_unit"]
        cred = None
        with closing(_connect()) as db:
            row = db.execute(
                "SELECT * FROM ho_credentials WHERE unit_code=? AND bridge=? AND capability=?",
                (unit["code"], canonical, capability),
            ).fetchone()
            cred = dict(row) if row else None
        if cred is not None:
            eligible = cred["status"] == CRED_VALID
            reason = f"授权凭据（来源 {cred['source']}{(' / ' + cred['handover_no']) if cred['handover_no'] else ''}）状态为「{cred['status']}」"
        else:
            same = str(unit.get("code", "")) == str(current.get("code", "")) or \
                str(unit.get("name", "")) == str(current.get("name", ""))
            eligible = same
            reason = ("按管养权移交链当前归属判定为"
                      f"「{current.get('name')}」（依据 {current.get('authority_source')}）")
        return {
            "unit": unit,
            "bridge": canonical,
            "capability": capability,
            "capability_label": CAPABILITY_LABELS[capability],
            "eligible": eligible,
            "reason": reason,
            "credential": cred,
            "current_unit": current,
        }

    def verify_qualifications(self, unit_ref: str, bridge: str) -> dict[str, Any]:
        """发布资格与归档资格分别查证，一次返回两份结论。"""
        return {
            "unit": self.resolve_unit(unit_ref),
            "bridge": self._canonical_bridge(bridge),
            "publish": self.check_eligibility(unit_ref, bridge, CAPABILITY_PUBLISH),
            "archive": self.check_eligibility(unit_ref, bridge, CAPABILITY_ARCHIVE),
        }

    def handover_verification(self, handover: dict[str, Any]) -> dict[str, Any]:
        """归档员视角：凭移交记录核对发布主体线索与现有归档权限。"""
        bridge = handover["bridges"][0] if handover.get("bridges") else handover["bridge"]
        archive_check = self.check_eligibility(
            handover.get("archive_unit") or handover["to_unit"], bridge, CAPABILITY_ARCHIVE)
        publish_check = self.check_eligibility(
            handover.get("publish_unit") or handover["to_unit"], bridge, CAPABILITY_PUBLISH)
        return {
            "bridge": bridge,
            "publish_subject": self.resolve_unit(handover["from_unit"]),
            "current_publish_unit": publish_check["current_unit"],
            "current_archive_unit": archive_check["current_unit"],
            "publish_qualification": publish_check,
            "archive_qualification": archive_check,
            "in_flight_applications": self.list_applications(bridge=bridge, status=APP_ACCEPTED),
            "open_conflicts": self.list_conflicts(bridge=bridge, status=CONFLICT_OPEN),
        }

    # ------------------------------------------------------------------
    # 移交记录登记
    # ------------------------------------------------------------------
    def register_handover(
        self,
        *,
        bridge: str | None = None,
        bridges: list[str] | None = None,
        from_unit: str,
        to_unit: str,
        from_unit_name: str | None = None,
        to_unit_name: str | None = None,
        publish_unit: str | None = None,
        archive_unit: str | None = None,
        handover_no: str | None = None,
        title: str = "管养权移交记录",
        scope_note: str = "",
        remark: str = "",
        status: str = HANDOVER_DONE,
    ) -> tuple[dict[str, Any] | None, str]:
        """登记管养权移交记录。

        移交范围只包含 ``bridge``/``bridges`` 指定的桥梁；登记完成即生效：
        接收单位取得指定桥梁的发布/归档凭据，原单位对应凭据标记失效。
        若该桥上存在原单位已受理未返回的在途发布申请，自动登记冲突。
        """
        scope = [str(b).strip() for b in (bridges or ([bridge] if bridge else [])) if str(b).strip()]
        if not scope:
            return None, "移交记录必须指定至少一座桥梁（参与移交的单位只处理指定桥梁）"
        from_ref = str(from_unit or "").strip()
        to_ref = str(to_unit or "").strip()
        if not from_ref or not to_ref:
            return None, "移交单位与接收单位均不能为空"
        if from_ref == to_ref:
            return None, "移交单位与接收单位不能是同一单位"

        canonical_scope = [self._canonical_bridge(b) for b in scope]
        from_obj = self.register_unit(from_ref, from_unit_name)
        to_obj = self.register_unit(to_ref, to_unit_name)
        publish_ref = publish_unit or to_ref
        archive_ref = archive_unit or to_ref
        publish_obj = self.register_unit(publish_ref) if publish_ref != to_ref else to_obj
        archive_obj = self.register_unit(archive_ref) if archive_ref != to_ref else to_obj

        with self._db() as db:
            next_id = db.execute("SELECT COALESCE(MAX(id),0)+1 AS n FROM ho_handovers").fetchone()["n"]
            no = handover_no or f"HO-{datetime.now().strftime('%Y%m%d')}-{next_id:04d}"
            try:
                cur = db.execute(
                    "INSERT INTO ho_handovers (handover_no, bridge, bridges, from_unit, to_unit,"
                    " publish_unit, archive_unit, title, status, scope_note, remark,"
                    " conflict_count, created_at, completed_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?, 0, ?, ?)",
                    (no, canonical_scope[0], json.dumps(canonical_scope, ensure_ascii=False),
                     from_obj["code"], to_obj["code"], publish_obj["code"], archive_obj["code"],
                     title, status, scope_note, remark, _now(),
                     _now() if status == HANDOVER_DONE else ""),
                )
            except sqlite3.IntegrityError:
                row = db.execute("SELECT * FROM ho_handovers WHERE handover_no=?", (no,)).fetchone()
                return self.get_handover(row["id"]), f"移交记录 {no} 已存在，直接查回原记录"
            hid = cur.lastrowid

            # 写入/更新授权凭据：接收方取得两项资格，移交方对应资格失效。
            credential_specs = [
                (publish_obj["code"], canonical_scope, CAPABILITY_PUBLISH, CRED_VALID),
                (archive_obj["code"], canonical_scope, CAPABILITY_ARCHIVE, CRED_VALID),
                (from_obj["code"], canonical_scope, CAPABILITY_PUBLISH, CRED_SUPERSEDED),
                (from_obj["code"], canonical_scope, CAPABILITY_ARCHIVE, CRED_SUPERSEDED),
            ]
            for unit_code, bridge_list, capability, cred_status in credential_specs:
                for bname in bridge_list:
                    db.execute(
                        "INSERT INTO ho_credentials (unit_code, bridge, capability, status, source,"
                        " handover_no, updated_at) VALUES (?,?,?,?, 'handover', ?, ?)"
                        " ON CONFLICT(unit_code, bridge, capability) DO UPDATE SET"
                        " status=excluded.status, source=excluded.source,"
                        " handover_no=excluded.handover_no, updated_at=excluded.updated_at",
                        (unit_code, bname, capability, cred_status, no, _now()),
                    )
            self._add_event(db, "handover", hid, "register_handover",
                            actor_unit=to_obj["code"],
                            detail=f"{from_obj['name']} → {to_obj['name']}，指定桥梁：{'、'.join(canonical_scope)}")

        handover = self.get_handover(hid)
        conflicts = self._scan_conflicts_for_handover(handover)
        handover["conflict_count"] = len(conflicts)
        if conflicts:
            with self._db() as db:
                db.execute("UPDATE ho_handovers SET conflict_count=? WHERE id=?",
                           (len(conflicts), hid))
            handover["conflicts"] = conflicts
        message = (f"移交记录 {no} 已登记：{from_obj['name']} 将 {'、'.join(canonical_scope)} "
                   f"的管养权移交至 {to_obj['name']}；发布资格与归档资格已分别写入授权凭据")
        if conflicts:
            message += f"；发现 {len(conflicts)} 起在途办理冲突，已登记待确认"
        return handover, message

    def complete_handover(self, handover_id: int) -> tuple[dict[str, Any] | None, str]:
        handover = self.get_handover(handover_id)
        if handover is None:
            return None, f"移交记录 {handover_id} 不存在"
        if handover["status"] == HANDOVER_DONE:
            return handover, f"移交记录 {handover['handover_no']} 已完成交接"
        with self._db() as db:
            db.execute("UPDATE ho_handovers SET status=?, completed_at=? WHERE id=?",
                       (HANDOVER_DONE, _now(), handover_id))
            self._add_event(db, "handover", handover_id, "complete_handover",
                            detail="接收单位完成交接")
        handover = self.get_handover(handover_id)
        conflicts = self._scan_conflicts_for_handover(handover)
        return handover, f"移交记录 {handover['handover_no']} 交接完成"

    # ------------------------------------------------------------------
    # 发布者台账（历史确认者只增可查）
    # ------------------------------------------------------------------
    def record_publisher(
        self,
        report: dict[str, Any],
        *,
        unit: str | None = None,
        publisher_name: str | None = None,
        source: str = "review_action",
        application_no: str = "",
    ) -> dict[str, Any]:
        """把报告的已确认发布主体写入只增台账；同一来源重复记录幂等。"""
        report_id = int(report["id"])
        bridge = report.get("对应桥梁", "")
        if unit:
            unit_obj = self.resolve_unit(unit)
            unit_code = unit_obj["code"] if unit_obj else str(unit)
            unit_name = unit_obj["name"] if unit_obj else str(unit)
        else:
            authority = self.authority_chain(bridge) if bridge else None
            current = authority["publish_unit"] if authority else None
            unit_code = current["code"] if current else "unknown"
            unit_name = current["name"] if current else (report.get("编制人") or "未明确单位")
        publisher_name = publisher_name or report.get("编制人") or ""
        with self._db() as db:
            cur = db.execute(
                "INSERT OR IGNORE INTO ho_report_publishers"
                " (report_id, report_no, unit_code, unit_name, publisher_name, source,"
                " application_no, confirmed_at) VALUES (?,?,?,?,?,?,?,?)",
                (report_id, report.get("报告编号", ""), unit_code, unit_name,
                 publisher_name, source, application_no, _now()),
            )
            row = db.execute(
                "SELECT * FROM ho_report_publishers WHERE report_id=? AND unit_code=?"
                " AND source=? AND application_no=?",
                (report_id, unit_code, source, application_no),
            ).fetchone()
            self._add_event(db, "report", report_id, "record_publisher",
                            actor_unit=unit_code,
                            detail=f"确认发布主体：{unit_name}（{source}）")
        return dict(row) if row else {"report_id": report_id, "unit_code": unit_code,
                                      "unit_name": unit_name}

    def list_publishers(self, report_id: int) -> list[dict[str, Any]]:
        with closing(_connect()) as db:
            rows = db.execute(
                "SELECT * FROM ho_report_publishers WHERE report_id=? ORDER BY id",
                (report_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def backfill_seed_publishers(self) -> int:
        """为种子数据中已是「已发布」的历史报告补登确认发布者。"""
        count = 0
        for report in store.rows("report_generate"):
            if report.get("status") != "已发布":
                continue
            existing = self.list_publishers(int(report["id"]))
            if existing:
                continue
            bridge_row = self.find_bridge(report.get("对应桥梁", ""))
            owner = bridge_row.get("管养单位", "") if bridge_row else ""
            self.record_publisher(
                report,
                unit=owner or report.get("编制人") or "历史发布单位",
                publisher_name=report.get("编制人"),
                source="seed_history",
            )
            count += 1
        return count

    def publisher_subject(self, report_id: int) -> dict[str, Any] | None:
        """当前发布主体：优先在途发布申请的发出单位，否则取最近一条确认台账。"""
        apps = self.list_applications(report_id=report_id)
        in_flight = [a for a in apps if a["status"] == APP_ACCEPTED]
        if in_flight:
            app = sorted(in_flight, key=lambda a: a["id"])[-1]
            return {
                "unit_code": app["unit_code"], "unit_name": app["unit_name"],
                "source": "in_flight_publish_application",
                "application_no": app["application_no"], "status": app["status"],
                "receipt_no": app.get("receipt_no"),
            }
        publishers = self.list_publishers(report_id)
        if publishers:
            latest = publishers[-1]
            return {
                "unit_code": latest["unit_code"], "unit_name": latest["unit_name"],
                "publisher_name": latest.get("publisher_name", ""),
                "source": latest["source"], "application_no": latest.get("application_no", ""),
                "confirmed_at": latest["confirmed_at"],
            }
        return None

    # ------------------------------------------------------------------
    # 发布申请（幂等 + 回执 + 原办理去向）
    # ------------------------------------------------------------------
    def find_report(self, report_id: int | None = None, report_no: str | None = None) -> dict[str, Any] | None:
        if report_id is not None:
            return store.find("report_generate", int(report_id))
        if report_no:
            return store.find_by_field("report_generate", "报告编号", str(report_no).strip())
        return None

    def _decorate_application(self, row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        app = dict(row)
        for key in ("eligibility_json", "route_json", "receipt_json"):
            try:
                app[key.removesuffix("_json")] = json.loads(app.get(key) or "{}")
            except (json.JSONDecodeError, AttributeError):
                app[key.removesuffix("_json")] = {}
        app["events"] = self._list_events("application", app["id"])
        return app

    def _list_events(self, entity_type: str, entity_id: int) -> list[dict[str, Any]]:
        with closing(_connect()) as db:
            rows = db.execute(
                "SELECT id, event_type, actor_unit, detail, created_at FROM ho_events"
                " WHERE entity_type=? AND entity_id=? ORDER BY id",
                (entity_type, entity_id),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_application(self, *, application_id: int | None = None,
                        application_no: str | None = None,
                        idempotency_key: str | None = None) -> dict[str, Any] | None:
        with closing(_connect()) as db:
            if application_id is not None:
                row = db.execute("SELECT * FROM ho_publish_applications WHERE id=?",
                                 (application_id,)).fetchone()
            elif application_no:
                row = db.execute("SELECT * FROM ho_publish_applications WHERE application_no=?",
                                 (application_no,)).fetchone()
            elif idempotency_key:
                row = db.execute("SELECT * FROM ho_publish_applications WHERE idempotency_key=?",
                                 (idempotency_key,)).fetchone()
            else:
                return None
            return self._decorate_application(row) if row else None

    def list_applications(self, *, report_id: int | None = None,
                          report_no: str | None = None, unit: str | None = None,
                          bridge: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM ho_publish_applications WHERE 1=1"
        params: list[Any] = []
        if report_id is not None:
            sql += " AND report_id=?"
            params.append(int(report_id))
        if report_no:
            sql += " AND report_no=?"
            params.append(str(report_no))
        if unit:
            unit_obj = self.resolve_unit(unit)
            sql += " AND (unit_code=? OR unit_name=?)"
            params.extend([unit_obj["code"], unit_obj["name"]])
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY id"
        with closing(_connect()) as db:
            rows = db.execute(sql, params).fetchall()
            apps = [self._decorate_application(r) for r in rows]
        if bridge:
            canonical = self._canonical_bridge(bridge)
            apps = [a for a in apps if a["bridge"] == canonical or a["bridge"] == str(bridge)]
        return apps

    def submit_publish(
        self,
        *,
        report_id: int | None = None,
        report_no: str | None = None,
        unit: str,
        idempotency_key: str | None = None,
        application_no: str | None = None,
        remark: str = "",
        interrupted: bool = False,
    ) -> tuple[dict[str, Any] | None, str]:
        """发出评估发布申请。

        - 同一 ``idempotency_key`` 重复提交（含断线重试）只查回原申请；
        - 未显式给键时，同一单位对同一报告仍有在途申请则按重试查回；
        - 首次受理即生成唯一发布回执与固化的办理去向，重试不新增。
        """
        report = self.find_report(report_id, report_no)
        if report is None:
            return None, "评估报告不存在，无法发出发布申请"
        bridge = str(report.get("对应桥梁", "")).strip()
        if not bridge:
            return None, f"报告 {report.get('报告编号')} 缺少对应桥梁，无法确定授权范围"
        unit_obj = self.resolve_unit(unit)
        if unit_obj is None:
            return None, "发布单位不能为空"
        canonical = self._canonical_bridge(bridge)

        key = (idempotency_key or "").strip() or None
        if key is None:
            open_apps = self.list_applications(report_id=int(report["id"]),
                                               unit=unit_obj["code"], status=APP_ACCEPTED)
            if open_apps:
                return self._replay(open_apps[-1], reason="同单位同报告存在在途发布申请，按断线重试查回原申请")
            key = f"AUTO-PUB-{report['id']}-{unit_obj['code']}-{uuid.uuid4().hex[:8]}"

        existing = self.get_application(idempotency_key=key)
        if existing is not None:
            return self._replay(existing, reason="幂等键命中原发布申请，查回原办理去向与原发布回执")

        eligibility = self.check_eligibility(unit_obj["code"], canonical, CAPABILITY_PUBLISH)
        now = _now()
        route = {
            "route_code": ROUTE_CODE,
            "route_name": ROUTE_NAME,
            "destination": "报告发布审核岗：受理后返回审核结果",
            "bridge": canonical,
            "queue": f"eval-report-publish/{canonical}",
            "routed_unit_code": unit_obj["code"],
            "routed_unit_name": unit_obj["name"],
            "snapshot_note": "办理去向在首次受理时固化，管养权移交后重试仍查回此去向",
        }
        route_to = f"{unit_obj['name']} · {ROUTE_NAME}（{canonical}）"

        with self._db() as db:
            next_id = db.execute(
                "SELECT COALESCE(MAX(id),0)+1 AS n FROM ho_publish_applications"
            ).fetchone()["n"]
            app_no = application_no or f"PUB-{datetime.now().strftime('%Y%m%d')}-{next_id:04d}"
            receipt_no = f"RC-{datetime.now().strftime('%Y%m%d')}-{next_id:04d}"
            receipt = {
                "receipt_no": receipt_no,
                "application_no": app_no,
                "report_id": int(report["id"]),
                "report_no": report.get("报告编号", ""),
                "bridge": canonical,
                "publisher_unit_code": unit_obj["code"],
                "publisher_unit_name": unit_obj["name"],
                "issued_at": now,
                "route_to": route_to,
                "status": APP_ACCEPTED,
            }
            try:
                cur = db.execute(
                    "INSERT INTO ho_publish_applications (application_no, idempotency_key,"
                    " report_id, report_no, bridge, unit_code, unit_name, eligibility_json,"
                    " status, interrupted, route_code, route_name, route_to, route_json,"
                    " receipt_no, receipt_json, retry_count, remark, created_at, updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?)",
                    (app_no, key, int(report["id"]), report.get("报告编号", ""), canonical,
                     unit_obj["code"], unit_obj["name"],
                     json.dumps(eligibility, ensure_ascii=False),
                     APP_ACCEPTED, 1 if interrupted else 0,
                     ROUTE_CODE, ROUTE_NAME, route_to,
                     json.dumps(route, ensure_ascii=False), receipt_no,
                     json.dumps(receipt, ensure_ascii=False), remark, now, now),
                )
            except sqlite3.IntegrityError:
                row = db.execute(
                    "SELECT * FROM ho_publish_applications WHERE idempotency_key=?", (key,)
                ).fetchone()
                return self._replay(self._decorate_application(row),
                                    reason="并发提交命中同一幂等键，查回原发布申请")
            app_id = cur.lastrowid
            self._add_event(db, "application", app_id, "submitted",
                            actor_unit=unit_obj["code"],
                            detail=f"发出评估发布申请 {app_no}，办理去向：{route_to}")
            self._add_event(db, "application", app_id, "receipt_issued",
                            actor_unit=unit_obj["code"], detail=f"生成发布回执 {receipt_no}")
            if interrupted:
                self._add_event(db, "application", app_id, "connection_lost",
                                actor_unit=unit_obj["code"],
                                detail="客户端发出后断线，申请与回执已持久化，可凭原申请重试")
            row = db.execute("SELECT * FROM ho_publish_applications WHERE id=?", (app_id,)).fetchone()
            app = self._decorate_application(row)

        app["replayed"] = False
        app["eligibility_check"] = eligibility
        warning = "" if eligibility["eligible"] else (
            f"注意：提交时发布资格查证未通过（{eligibility['reason']}），申请仍登记为在途凭据供归档员核对")
        message = (f"发布申请 {app_no} 已受理并生成回执 {receipt_no}，办理去向：{route_to}")
        if warning:
            message += f"；{warning}"
        if interrupted:
            message += "；已模拟断线，重试将查回原申请"
        return app, message

    def _replay(self, app: dict[str, Any], *, reason: str) -> tuple[dict[str, Any], str]:
        """重试命中已有申请：只增加重试痕迹，绝不新建申请或回执。"""
        with self._db() as db:
            db.execute(
                "UPDATE ho_publish_applications SET retry_count=retry_count+1, updated_at=?"
                " WHERE id=?", (_now(), app["id"]),
            )
            self._add_event(db, "application", app["id"], "retried",
                            actor_unit=app["unit_code"], detail=reason)
            row = db.execute("SELECT * FROM ho_publish_applications WHERE id=?",
                             (app["id"],)).fetchone()
            fresh = self._decorate_application(row)
        fresh["replayed"] = True
        fresh["replay_reason"] = reason
        return fresh, (f"重试命中原发布申请 {fresh['application_no']}：办理去向仍为"
                       f"「{fresh['route_to']}」，发布回执 {fresh.get('receipt_no')} 唯一不变，"
                       "未新增回执")

    def retry_publish(self, *, application_id: int | None = None,
                      application_no: str | None = None,
                      idempotency_key: str | None = None) -> tuple[dict[str, Any] | None, str]:
        app = self.get_application(application_id=application_id,
                                   application_no=application_no,
                                   idempotency_key=idempotency_key)
        if app is None:
            return None, "未找到对应的原发布申请，无法重试"
        return self._replay(app, reason="断线后按原申请重试，查回原办理去向")

    def mark_interrupted(self, application_id: int) -> tuple[dict[str, Any] | None, str]:
        app = self.get_application(application_id=application_id)
        if app is None:
            return None, f"发布申请 {application_id} 不存在"
        with self._db() as db:
            db.execute("UPDATE ho_publish_applications SET interrupted=1, updated_at=? WHERE id=?",
                       (_now(), application_id))
            self._add_event(db, "application", application_id, "connection_lost",
                            actor_unit=app["unit_code"], detail="模拟客户端断线")
        return self.get_application(application_id=application_id), "已标记发布申请断线在途"

    def return_application(self, application_id: int, *, remark: str = "") -> tuple[dict[str, Any] | None, str]:
        """原办理链路返回审核结果：申请办结，并把报告推进到「已发布」进入归档待办。

        发布主体始终以申请受理时固化的单位为准（即使期间完成移交），
        并写入历史发布者台账；关联冲突随之解除。
        """
        app = self.get_application(application_id=application_id)
        if app is None:
            return None, f"发布申请 {application_id} 不存在"
        if app["status"] == APP_RETURNED:
            return app, f"发布申请 {app['application_no']} 已返回，无需重复办理"
        with self._db() as db:
            db.execute(
                "UPDATE ho_publish_applications SET status=?, returned_at=?, updated_at=? WHERE id=?",
                (APP_RETURNED, _now(), _now(), application_id),
            )
            self._add_event(db, "application", application_id, "review_returned",
                            actor_unit=app["unit_code"],
                            detail=f"原办理链路返回审核结果 {('；' + remark) if remark else ''}")

        report = self.find_report(report_id=app["report_id"])
        if report is not None and report.get("status") in ("编制中", "待审核"):
            # 审核结果落地：走报告标准状态机（事务内会触发发布者台账钩子）。
            from app.services.report_generate import ReportGenerateService

            entry, msg = ReportGenerateService().run_action(
                report["id"], "审核发布", actor=app["unit_code"])
            if entry is None:
                return app, f"申请已返回，但报告发布流转失败：{msg}"
        elif report is not None:
            self.record_publisher(
                report, unit=app["unit_code"], publisher_name=report.get("编制人"),
                source="publish_application", application_no=app["application_no"])

        resolved = self.resolve_conflict_for_application(application_id, remark="原单位审核结果已返回")
        fresh = self.get_application(application_id=application_id)
        fresh["conflicts_resolved"] = resolved
        return fresh, (f"发布申请 {app['application_no']} 的原审核结果已返回，"
                       f"发布主体仍为「{app['unit_name']}」；报告审核结果已进入归档待办")

    # ------------------------------------------------------------------
    # 冲突登记与处理
    # ------------------------------------------------------------------
    def _scan_conflicts_for_handover(self, handover: dict[str, Any] | None) -> list[dict[str, Any]]:
        if handover is None:
            return []
        result: list[dict[str, Any]] = []
        scope = handover.get("bridges") or [handover["bridge"]]
        for bridge in scope:
            for app in self.list_applications(bridge=bridge, status=APP_ACCEPTED):
                with closing(_connect()) as db, db:
                    existing = db.execute(
                        "SELECT * FROM ho_conflicts WHERE application_id=? AND status=?",
                        (app["id"], CONFLICT_OPEN),
                    ).fetchone()
                    if existing is None:
                        next_id = db.execute(
                            "SELECT COALESCE(MAX(id),0)+1 AS n FROM ho_conflicts").fetchone()["n"]
                        conflict_no = f"CFL-{datetime.now().strftime('%Y%m%d')}-{next_id:04d}"
                        parties = {
                            "original_unit": app["unit_name"],
                            "original_unit_code": app["unit_code"],
                            "handover_from": handover["from_unit"],
                            "handover_to": handover["to_unit"],
                            "application_no": app["application_no"],
                            "handover_no": handover["handover_no"],
                        }
                        detail = (f"原单位「{app['unit_name']}」的发布申请 {app['application_no']} "
                                  f"已受理尚未返回；移交记录 {handover['handover_no']} 已由"
                                  f"「{handover['to_unit_view']['name'] if handover.get('to_unit_view') else handover['to_unit']}」"
                                  f"接收桥梁「{bridge}」管养权，同一份报告 {app['report_no']} 上"
                                  "出现两次办理，需归档员核对谁还需要确认")
                        cur = db.execute(
                            "INSERT INTO ho_conflicts (conflict_no, report_id, report_no, bridge,"
                            " handover_id, handover_no, application_id, application_no, kind,"
                            " status, parties_json, detail, created_at)"
                            " VALUES (?,?,?,?,?,?,?,?, '在途办理冲突', ?, ?, ?, ?)",
                            (conflict_no, app["report_id"], app["report_no"], bridge,
                             handover["id"], handover["handover_no"], app["id"],
                             app["application_no"], CONFLICT_OPEN,
                             json.dumps(parties, ensure_ascii=False), detail, _now()),
                        )
                        cid = cur.lastrowid
                        self._add_event(db, "conflict", cid, "conflict_detected",
                                        actor_unit=handover["to_unit"], detail=detail)
                        row = db.execute("SELECT * FROM ho_conflicts WHERE id=?", (cid,)).fetchone()
                        result.append(self._decorate_conflict(row))
                    else:
                        result.append(self._decorate_conflict(existing))
        return result

    @staticmethod
    def _decorate_conflict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        item = dict(row)
        try:
            item["parties"] = json.loads(item.get("parties_json") or "{}")
        except json.JSONDecodeError:
            item["parties"] = {}
        return item

    def list_conflicts(self, *, report_id: int | None = None, bridge: str | None = None,
                       status: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM ho_conflicts WHERE 1=1"
        params: list[Any] = []
        if report_id is not None:
            sql += " AND report_id=?"
            params.append(int(report_id))
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY id DESC"
        with closing(_connect()) as db:
            rows = db.execute(sql, params).fetchall()
            conflicts = [self._decorate_conflict(r) for r in rows]
        if bridge:
            canonical = self._canonical_bridge(bridge)
            conflicts = [c for c in conflicts if c["bridge"] == canonical or c["bridge"] == str(bridge)]
        return conflicts

    def resolve_conflict(self, conflict_id: int, *, remark: str = "") -> tuple[dict[str, Any] | None, str]:
        with self._db() as db:
            row = db.execute("SELECT * FROM ho_conflicts WHERE id=?", (conflict_id,)).fetchone()
            if row is None:
                return None, f"冲突记录 {conflict_id} 不存在"
            db.execute("UPDATE ho_conflicts SET status=?, resolved_at=?, resolve_remark=? WHERE id=?",
                       (CONFLICT_RESOLVED, _now(), remark, conflict_id))
            self._add_event(db, "conflict", conflict_id, "conflict_resolved",
                            detail=remark or "冲突已协调解决")
            fresh = self._decorate_conflict(db.execute(
                "SELECT * FROM ho_conflicts WHERE id=?", (conflict_id,)).fetchone())
        return fresh, f"冲突 {fresh['conflict_no']} 已解决"

    def resolve_conflict_for_application(self, application_id: int, *, remark: str = "") -> int:
        with self._db() as db:
            cur = db.execute(
                "UPDATE ho_conflicts SET status=?, resolved_at=?, resolve_remark=?"
                " WHERE application_id=? AND status=?",
                (CONFLICT_RESOLVED, _now(), remark, application_id, CONFLICT_OPEN),
            )
            return cur.rowcount

    # ------------------------------------------------------------------
    # 归档待办与报告授权视图
    # ------------------------------------------------------------------
    def pending_confirmations(self, report_id: int) -> list[dict[str, Any]]:
        """该报告上仍需原办理链路确认的在途发布。"""
        pending = []
        for app in self.list_applications(report_id=report_id, status=APP_ACCEPTED):
            pending.append({
                "application_id": app["id"],
                "application_no": app["application_no"],
                "receipt_no": app.get("receipt_no"),
                "unit_code": app["unit_code"],
                "unit_name": app["unit_name"],
                "bridge": app["bridge"],
                "route_to": app["route_to"],
                "route_code": app["route_code"],
                "status": app["status"],
                "interrupted": bool(app.get("interrupted")),
                "waiting_for": f"「{app['unit_name']}」原发布审核链路返回结果",
                "created_at": app["created_at"],
            })
        return pending

    def list_archive_todos(self, *, unit: str | None = None, bridge: str | None = None) -> list[dict[str, Any]]:
        """审核结果已落到归档待办（报告状态=已发布）的清单，附当前可办结单位。"""
        requested_unit = self.resolve_unit(unit) if unit else None
        requested_code = requested_unit["code"] if requested_unit else None
        requested_name = requested_unit["name"] if requested_unit else None
        todos: list[dict[str, Any]] = []
        for report in store.rows("report_generate"):
            if report.get("status") != "已发布":
                continue
            bridge_name = str(report.get("对应桥梁", ""))
            if bridge:
                canonical = self._canonical_bridge(bridge)
                if bridge_name != canonical and bridge_name != str(bridge):
                    continue
            authority = self.authority_chain(bridge_name)
            archive_unit = authority["archive_unit"]
            open_conflicts = self.list_conflicts(report_id=int(report["id"]), status=CONFLICT_OPEN)
            pending = self.pending_confirmations(int(report["id"]))
            closable = [archive_unit]
            # 显式持有该桥归档有效凭据的单位也列入可办结范围
            with closing(_connect()) as db:
                cred_rows = db.execute(
                    "SELECT unit_code FROM ho_credentials WHERE bridge=? AND capability=?"
                    " AND status=?", (bridge_name, CAPABILITY_ARCHIVE, CRED_VALID)).fetchall()
            for cr in cred_rows:
                u = self.resolve_unit(cr["unit_code"])
                if u and not any(c["code"] == u["code"] for c in closable):
                    closable.append(u)
            todo = {
                "report_id": report["id"],
                "报告编号": report.get("报告编号"),
                "对应桥梁": bridge_name,
                "报告类型": report.get("报告类型"),
                "评估等级": report.get("评估等级"),
                "编制人": report.get("编制人"),
                "status": report.get("status"),
                "archive_todo": True,
                "current_archive_unit": archive_unit,
                "current_publish_unit": authority["publish_unit"],
                "closable_by": closable,
                "publisher_subject": self.publisher_subject(int(report["id"])),
                "confirmed_publishers": self.list_publishers(int(report["id"])),
                "pending_confirmations": pending,
                "open_conflict_count": len(open_conflicts),
                "conflicts": open_conflicts,
            }
            if requested_code is not None:
                can_close = any(
                    c.get("code") == requested_code or c.get("name") == requested_name
                    for c in closable)
                todo["requested_unit_can_archive"] = can_close
                if not can_close:
                    continue
            todos.append(todo)
        return todos

    def report_authority(self, report_id: int) -> dict[str, Any] | None:
        report = store.find("report_generate", int(report_id))
        if report is None:
            return None
        bridge = str(report.get("对应桥梁", ""))
        authority = self.authority_chain(bridge) if bridge else None
        return {
            "report": report,
            "bridge": bridge,
            "in_archive_todo": report.get("status") == "已发布",
            "authority": authority,
            "qualification_checks": {
                CAPABILITY_PUBLISH: self.check_eligibility(
                    authority["publish_unit"]["code"], bridge, CAPABILITY_PUBLISH)
                if authority else None,
                CAPABILITY_ARCHIVE: self.check_eligibility(
                    authority["archive_unit"]["code"], bridge, CAPABILITY_ARCHIVE)
                if authority else None,
            },
            "publisher_subject": self.publisher_subject(int(report_id)),
            "confirmed_publishers": self.list_publishers(int(report_id)),
            "publish_applications": self.list_applications(report_id=int(report_id)),
            "pending_confirmations": self.pending_confirmations(int(report_id)),
            "conflicts": self.list_conflicts(report_id=int(report_id)),
            "open_conflicts": self.list_conflicts(report_id=int(report_id), status=CONFLICT_OPEN),
            "closable_archive_units": (
                [authority["archive_unit"]] if authority else []
            ),
        }

    def archive_report(self, report_id: int, unit_ref: str, *, remark: str = "") -> tuple[dict[str, Any] | None, str]:
        """由当前持有归档资格的单位办结报告归档；资格不通过直接拒绝。"""
        report = store.find("report_generate", int(report_id))
        if report is None:
            return None, f"评估报告 {report_id} 不存在"
        if report.get("status") != "已发布":
            return None, (f"报告 {report.get('报告编号')} 当前状态为「{report.get('status')}」，"
                          "审核结果尚未落到归档待办，不能办结归档")
        bridge = str(report.get("对应桥梁", ""))
        check = self.check_eligibility(unit_ref, bridge, CAPABILITY_ARCHIVE)
        if not check["eligible"]:
            return None, (f"单位「{check['unit'].get('name')}」不持有桥梁「{check['bridge']}」的"
                          f"现行归档权限（{check['reason']}）；当前仍可办结该报告的单位为"
                          f"「{check['current_unit'].get('name')}」")
        from app.services.report_generate import ReportGenerateService

        entry, msg = ReportGenerateService().run_action(
            int(report_id), "归档报告", actor=check["unit"].get("code"))
        if entry is None:
            return None, msg
        with self._db() as db:
            self._add_event(db, "report", int(report_id), "archive_completed",
                            actor_unit=check["unit"].get("code", ""),
                            detail=f"由「{check['unit'].get('name')}」办结归档 {remark}".strip())
        view = self.report_authority(int(report_id))
        warnings: list[str] = []
        if view and view["open_conflicts"]:
            warnings.append(f"仍有 {len(view['open_conflicts'])} 起在途办理冲突未解决，已保留核对记录")
        result = {
            "report": entry,
            "archived_by": check["unit"],
            "authority": view["authority"] if view else None,
            "warnings": warnings,
            "open_conflicts": view["open_conflicts"] if view else [],
        }
        message = f"评估报告 {entry.get('报告编号')} 已由「{check['unit'].get('name')}」办结归档"
        if warnings:
            message += "；" + "；".join(warnings)
        return result, message

    # ------------------------------------------------------------------
    # 中文别名（便于按业务语言直接调用）
    # ------------------------------------------------------------------
    登记管养单位 = register_unit
    登记移交记录 = register_handover
    查询移交记录 = list_handovers
    查证资格 = verify_qualifications
    查询归档待办 = list_archive_todos
    报告授权视图 = report_authority
    提交发布申请 = submit_publish
    重试发布申请 = retry_publish
    查询发布申请 = get_application
    登记冲突 = _scan_conflicts_for_handover
    解决冲突 = resolve_conflict
    办结归档 = archive_report
    查询发布者台账 = list_publishers


handover_service = HandoverService()
