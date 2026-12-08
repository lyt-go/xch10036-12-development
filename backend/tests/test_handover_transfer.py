"""管养权移交 + 在途发布授权的验收测试。

完整复现需求中的场景脚本：
1. A 单位对指定桥梁的评估报告发出评估发布，申请受理后断线；
2. 登记 A → B 的管养权移交（仅指定桥梁）；
3. B 重开归档待办/报告授权视图，能查到当前仍可办结的单位是 B，
   并判断出 A 的在途发布还需要原链路确认（冲突已登记）；
4. A 凭原幂等键/申请重试，只能查回原办理去向与原发布回执，不新增回执；
5. 发布资格与归档资格分别查证，移交后 A 的两项新办资格失效、B 有效；
6. 历史报告已确认的发布者在移交后保持可查；
7. 其他桥梁的待归档项与授权不受本次调整影响；
8. A 的原审核返回后冲突解除，A 不能再归档、B 可以办结。

运行：
    cd backend && .venv/bin/python -m pytest tests/test_handover_transfer.py -q
"""

from __future__ import annotations

import os
import sys
import tempfile
import uuid

# 独立运行时使用临时数据库；与 test_cross_module 同进程运行时复用其已初始化的库。
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
_tmpdir = tempfile.mkdtemp(prefix="test_handover_db_")
os.environ.setdefault("WORKBENCH_DB", os.path.join(_tmpdir, "workbench.sqlite3"))

import pytest  # noqa: E402

from app.store import store  # noqa: E402
from app.services.bridge_register import BridgeRegisterService  # noqa: E402
from app.services.report_generate import ReportGenerateService  # noqa: E402
from app.services.handover import (  # noqa: E402
    CAPABILITY_ARCHIVE,
    CAPABILITY_PUBLISH,
    handover_service as ho,
)


def _suffix() -> str:
    return uuid.uuid4().hex[:10]


def _make_bridge(bridge_name: str, owner_name: str) -> dict:
    service = BridgeRegisterService()
    entry, missing = service.create_entry({
        "桥梁编号": f"BRID-HT-{uuid.uuid4().hex[:8]}",
        "桥梁名称": bridge_name,
        "结构类型": "连续梁桥",
        "跨度等级": "大型",
        "建成年代": "2026年",
        "管养单位": owner_name,
        "登记人": owner_name,
        "备注说明": "管养权移交验收场景桥梁",
    })
    assert entry is not None and not missing, f"桥梁登记失败: {missing}"
    service.run_action(entry["id"], "确认建档")
    return entry


def _make_report(bridge_name: str, report_no: str, *, author: str = "测试工程师") -> dict:
    service = ReportGenerateService()
    entry, missing = service.create_entry({
        "报告编号": report_no,
        "对应桥梁": bridge_name,
        "报告类型": "季度安全评估报告",
        "评估等级": "B级-结构安全",
        "主要结论": "移交场景验收用报告",
        "编制人": author,
        "编制日期": "2026-12-08",
        "备注说明": "管养权移交与在途发布测试",
    })
    assert entry is not None and not missing, f"报告登记失败: {missing}"
    return entry


def _publish_review_to_archive_todo(report_id: int, actor: str) -> None:
    """把报告推进到「已发布」——审核结果落到归档待办。"""
    service = ReportGenerateService()
    entry, msg = service.run_action(report_id, "提交审核")
    assert entry is not None and entry["status"] == "待审核", msg
    entry, msg = service.run_action(report_id, "审核发布", actor=actor)
    assert entry is not None and entry["status"] == "已发布", msg


class TestHistoricalPublisherLedger:
    """历史报告已经确认的发布者保持可查。"""

    def test_seed_published_report_publisher_backfilled(self):
        """种子 REPO-001（珠江跨海大桥，已发布）应有历史确认发布者台账。"""
        publishers = ho.list_publishers(1)
        assert publishers, "历史已发布报告的确认发布者应补登台账"
        seed = [p for p in publishers if p["source"] == "seed_history"]
        assert seed, "应存在 seed_history 来源的历史发布者记录"
        assert seed[0]["unit_name"] == "广东省管养局"
        assert seed[0]["publisher_name"] == "张丰龙"

        view = ho.report_authority(1)
        assert view is not None
        # 无论后续是否发生移交，台账记录始终可查
        assert any(p["unit_name"] == "广东省管养局" for p in view["confirmed_publishers"])

    def test_publisher_ledger_immutable_after_handover(self):
        """报告发布者台账只增不改：移交后原发布者仍在。"""
        sx = _suffix()
        bridge = f"台账桥-{sx}"
        unit_a = f"LED-A-{sx}"
        unit_b = f"LED-B-{sx}"
        ho.register_unit(unit_a, f"台账A单位-{sx}")
        ho.register_unit(unit_b, f"台账B单位-{sx}")
        _make_bridge(bridge, f"台账A单位-{sx}")
        report = _make_report(bridge, f"REPO-LED-{sx}")
        _publish_review_to_archive_todo(report["id"], actor=unit_a)

        before = ho.list_publishers(report["id"])
        assert any(p["unit_code"] == unit_a and p["source"] == "review_action"
                   for p in before)

        handover, msg = ho.register_handover(
            bridge=bridge, from_unit=unit_a, to_unit=unit_b)
        assert handover is not None, msg

        after = ho.list_publishers(report["id"])
        assert len(after) >= len(before)
        assert any(p["unit_code"] == unit_a and p["source"] == "review_action"
                   for p in after), "移交后原确认发布者必须保持可查"


class TestTransferScenarioEndToEnd:
    """提示词中的完整场景脚本。"""

    def test_a_disconnect_transfer_to_b_b_reopens_archive_a_retries(self):
        sx = _suffix()
        bridge_x = f"移交主桥-{sx}"
        bridge_y = f"隔离对照桥-{sx}"
        code_a, name_a = f"A-{sx}", f"A单位-{sx}"
        code_b, name_b = f"B-{sx}", f"B单位-{sx}"
        code_c, name_c = f"C-{sx}", f"C单位-{sx}"

        # 两座桥：X 归 A（本次移交对象），Y 归 C（不受影响对照）
        _make_bridge(bridge_x, name_a)
        _make_bridge(bridge_y, name_c)
        ho.register_unit(code_a, name_a)
        ho.register_unit(code_b, name_b)
        ho.register_unit(code_c, name_c)

        report_x = _make_report(bridge_x, f"REPO-HTX-{sx}")
        report_y = _make_report(bridge_y, f"REPO-HTY-{sx}")

        # 审核结果先落到归档待办：两份报告均为「已发布」
        _publish_review_to_archive_todo(report_x["id"], actor=code_a)
        _publish_review_to_archive_todo(report_y["id"], actor=code_c)

        # ---- 步骤 1：A 发出评估发布，受理后断线（带幂等键） ----
        idem_key = f"publish-key-{sx}"
        app1, msg = ho.submit_publish(
            report_id=report_x["id"], unit=code_a,
            idempotency_key=idem_key, interrupted=True)
        assert app1 is not None, f"A 发出发布申请失败: {msg}"
        assert app1["status"] == "已受理"
        assert app1["interrupted"] == 1
        assert app1["receipt_no"], "首次受理应生成发布回执"
        assert app1["route_to"], "首次受理应固化办理去向"
        receipt_no = app1["receipt_no"]
        route_to = app1["route_to"]
        app_no = app1["application_no"]
        # 提交时点 A 对 X 具备发布资格（桥梁档案管养单位即 A）
        assert app1["eligibility_check"]["eligible"] is True

        # ---- 步骤 2：登记 A → B 的移交，范围仅限 X ----
        handover, hmsg = ho.register_handover(
            bridge=bridge_x, from_unit=code_a, to_unit=code_b,
            from_unit_name=name_a, to_unit_name=name_b)
        assert handover is not None, f"移交登记失败: {hmsg}"
        assert handover["bridges"] == [bridge_x]
        assert handover["status"] == "交接完成"
        # 在途发布触发同报告两次办理冲突
        assert handover["conflict_count"] == 1
        conflicts = ho.list_conflicts(report_id=report_x["id"])
        assert len(conflicts) == 1
        conflict = conflicts[0]
        assert conflict["status"] == "未解决"
        assert conflict["application_no"] == app_no
        assert conflict["parties"]["handover_to"] == code_b

        # ---- 步骤 3：B 重开归档待办，查清当前仍可办结单位与待确认项 ----
        todos_b = ho.list_archive_todos(unit=code_b)
        todo_x = next((t for t in todos_b if t["report_id"] == report_x["id"]), None)
        assert todo_x is not None, "移交后 B 的归档待办应包含 X 报告"
        assert todo_x["requested_unit_can_archive"] is True
        assert todo_x["current_archive_unit"]["code"] == code_b, \
            "移交后 X 报告当前归档单位应为 B"

        view = ho.report_authority(report_x["id"])
        assert view is not None
        assert view["in_archive_todo"] is True
        assert view["closable_archive_units"][0]["code"] == code_b
        # B 能判断谁还需要确认：A 的在途申请
        pending = view["pending_confirmations"]
        assert len(pending) == 1
        assert pending[0]["unit_code"] == code_a
        assert pending[0]["application_no"] == app_no
        assert code_a in pending[0]["waiting_for"] or name_a in pending[0]["waiting_for"]
        # 发布主体核对：在途发布主体仍是 A；历史确认者台账也有 A
        assert view["publisher_subject"]["unit_code"] == code_a
        assert any(p["unit_code"] == code_a for p in view["confirmed_publishers"])
        assert len(view["open_conflicts"]) == 1

        # ---- 步骤 4：发布资格 / 归档资格分别查证 ----
        check_b = ho.verify_qualifications(code_b, bridge_x)
        assert check_b[CAPABILITY_PUBLISH]["eligible"] is True
        assert check_b[CAPABILITY_ARCHIVE]["eligible"] is True
        check_a = ho.verify_qualifications(code_a, bridge_x)
        assert check_a[CAPABILITY_PUBLISH]["eligible"] is False, \
            "移交后 A 不应再持有 X 的发布资格"
        assert check_a[CAPABILITY_ARCHIVE]["eligible"] is False, \
            "移交后 A 不应再持有 X 的归档资格"
        # 资格查证结论可独立调用
        pub_only = ho.check_eligibility(code_b, bridge_x, CAPABILITY_PUBLISH)
        arc_only = ho.check_eligibility(code_b, bridge_x, CAPABILITY_ARCHIVE)
        assert pub_only["capability"] == "publish" and pub_only["eligible"] is True
        assert arc_only["capability"] == "archive" and arc_only["eligible"] is True

        # ---- 步骤 5：A 断线重试，只能查回原去向与原回执 ----
        retry_app, retry_msg = ho.submit_publish(
            report_id=report_x["id"], unit=code_a, idempotency_key=idem_key)
        assert retry_app is not None, retry_msg
        assert retry_app["replayed"] is True
        assert retry_app["id"] == app1["id"], "重试不得新建发布申请"
        assert retry_app["application_no"] == app_no
        assert retry_app["route_to"] == route_to, "重试必须查回原办理去向"
        assert retry_app["receipt_no"] == receipt_no, "重试必须查回原发布回执"
        # 显式 retry 入口同样收敛到原申请
        retry2, _ = ho.retry_publish(application_id=app1["id"])
        assert retry2["id"] == app1["id"]
        assert retry2["receipt_no"] == receipt_no
        # 存储层面：该报告只有一份申请、一个回执号、一条回执签发事件
        apps_x = ho.list_applications(report_id=report_x["id"])
        assert len(apps_x) == 1, f"重试不得多出发布申请，got {len(apps_x)}"
        assert len({a["receipt_no"] for a in apps_x}) == 1
        receipt_events = [e for e in retry2["events"] if e["event_type"] == "receipt_issued"]
        assert len(receipt_events) == 1, "发布回执只能签发一次"
        assert retry2["retry_count"] >= 2

        # ---- 步骤 6：其他桥梁的待归档项不受授权调整影响 ----
        all_todos = ho.list_archive_todos()
        todo_y = next((t for t in all_todos if t["report_id"] == report_y["id"]), None)
        assert todo_y is not None, "Y 桥报告的归档待办应仍然存在"
        assert todo_y["current_archive_unit"]["code"] == code_c, \
            "未参与移交的 Y 桥当前归档单位必须仍是 C"
        assert todo_y["open_conflict_count"] == 0
        assert todo_y["pending_confirmations"] == []
        # 按单位过滤也隔离
        assert not any(t["report_id"] == report_y["id"]
                       for t in ho.list_archive_todos(unit=code_b))
        assert any(t["report_id"] == report_y["id"]
                   for t in ho.list_archive_todos(unit=code_c))
        # C 对 Y 的归档资格有效；A/B 对 Y 均无权限，移交凭据没有扩散
        assert ho.check_eligibility(code_c, bridge_y, CAPABILITY_ARCHIVE)["eligible"] is True
        assert ho.check_eligibility(code_a, bridge_y, CAPABILITY_ARCHIVE)["eligible"] is False
        assert ho.check_eligibility(code_b, bridge_y, CAPABILITY_ARCHIVE)["eligible"] is False

        # ---- 步骤 7：A 的原审核返回 -> 冲突解除；权限闸门决定谁能办结 ----
        returned, ret_msg = ho.return_application(app1["id"], remark="原单位审核结果返回")
        assert returned is not None, ret_msg
        assert returned["status"] == "已返回"
        assert ho.list_conflicts(report_id=report_x["id"], status="未解决") == []
        # 发布主体历史仍记 A（申请快照单位）
        pubs_x = ho.list_publishers(report_x["id"])
        assert any(p["unit_code"] == code_a for p in pubs_x)

        # A 已无归档权限，办结被拒绝并提示当前可办结单位
        blocked, block_msg = ho.archive_report(report_x["id"], code_a)
        assert blocked is None
        assert code_b in block_msg or name_b in block_msg
        # B 作为当前归档单位办结
        done, done_msg = ho.archive_report(report_x["id"], code_b)
        assert done is not None, done_msg
        assert store.find("report_generate", report_x["id"])["status"] == "已归档"
        # X 办结后离开归档待办；Y 不受影响仍在待办
        assert not any(t["report_id"] == report_x["id"] for t in ho.list_archive_todos())
        assert any(t["report_id"] == report_y["id"] for t in ho.list_archive_todos())


class TestConflictScopeAndGates:
    """冲突只覆盖移交指定桥梁；归档资格是办结闸门。"""

    def test_conflict_only_for_transferred_bridge(self):
        sx = _suffix()
        bx = f"冲突桥X-{sx}"
        by = f"冲突桥Y-{sx}"
        ua, ub, uc = f"CF-A-{sx}", f"CF-B-{sx}", f"CF-C-{sx}"
        ho.register_unit(ua, f"冲突A-{sx}")
        ho.register_unit(ub, f"冲突B-{sx}")
        ho.register_unit(uc, f"冲突C-{sx}")
        _make_bridge(bx, f"冲突A-{sx}")
        _make_bridge(by, f"冲突C-{sx}")
        rx = _make_report(bx, f"REPO-CFX-{sx}")
        ry = _make_report(by, f"REPO-CFY-{sx}")
        _publish_review_to_archive_todo(rx["id"], actor=ua)
        _publish_review_to_archive_todo(ry["id"], actor=uc)

        ax, _ = ho.submit_publish(report_id=rx["id"], unit=ua,
                                  idempotency_key=f"cf-x-{sx}")
        ay, _ = ho.submit_publish(report_id=ry["id"], unit=uc,
                                  idempotency_key=f"cf-y-{sx}")
        assert ax and ay

        record, msg = ho.register_handover(bridge=bx, from_unit=ua, to_unit=ub)
        assert record is not None, msg
        x_conflicts = ho.list_conflicts(bridge=bx)
        y_conflicts = ho.list_conflicts(bridge=by)
        assert len(x_conflicts) == 1 and x_conflicts[0]["application_id"] == ax["id"]
        assert y_conflicts == [], "其他桥梁的在途办理不应被本次移交登记为冲突"

    def test_archive_requires_review_landed(self):
        """报告还在编制/待审核时不能办结归档。"""
        sx = _suffix()
        bridge = f"闸门桥-{sx}"
        ua = f"GATE-A-{sx}"
        ho.register_unit(ua, f"闸门A-{sx}")
        _make_bridge(bridge, f"闸门A-{sx}")
        report = _make_report(bridge, f"REPO-GATE-{sx}")  # 编制中
        result, msg = ho.archive_report(report["id"], ua)
        assert result is None
        assert "归档待办" in msg or "已发布" in msg

    def test_retry_without_explicit_key_collapses_open_application(self):
        """未带幂等键时，同单位同报告的在途申请重试也查回原申请。"""
        sx = _suffix()
        bridge = f"无键桥-{sx}"
        ua = f"NOKEY-A-{sx}"
        ho.register_unit(ua, f"无键A-{sx}")
        _make_bridge(bridge, f"无键A-{sx}")
        report = _make_report(bridge, f"REPO-NOKEY-{sx}")
        app1, _ = ho.submit_publish(report_id=report["id"], unit=ua)
        app2, msg = ho.submit_publish(report_id=report["id"], unit=ua)
        assert app2["id"] == app1["id"], msg
        assert app2["receipt_no"] == app1["receipt_no"]
        assert len(ho.list_applications(report_id=report["id"])) == 1

    def test_handover_requires_bridge_scope(self):
        record, msg = ho.register_handover(
            from_unit="X", to_unit="Y")
        assert record is None
        assert "桥梁" in msg


class TestHandoverHttpApi:
    """通过 FastAPI 路由走一遍关键链路（需要 httpx，缺失时跳过）。"""

    def test_http_scenario(self):
        pytest.importorskip("httpx")
        from fastapi.testclient import TestClient
        from app.main import app

        client = TestClient(app)
        sx = _suffix()
        bridge = f"HTTP移交桥-{sx}"
        name_a, name_b = f"HTTP-A-{sx}", f"HTTP-B-{sx}"

        def post(path: str, body: dict):
            resp = client.post(path, json=body)
            assert resp.status_code == 200, resp.text
            return resp.json()

        # 登记桥梁与报告（通用资源接口）
        br = post("/api/bridge_register", {"values": {
            "桥梁编号": f"BRID-HTTP-{sx}", "桥梁名称": bridge,
            "结构类型": "梁桥", "管养单位": name_a}})
        assert br["ok"], br
        report = post("/api/report_generate", {"values": {
            "报告编号": f"REPO-HTTP-{sx}", "对应桥梁": bridge,
            "报告类型": "评估报告"}})
        assert report["ok"], report
        rid = report["entry"]["id"]
        post(f"/api/report_generate/{rid}/actions", {"action": "提交审核"})
        pub = post(f"/api/report_generate/{rid}/actions",
                   {"action": "审核发布", "unit": name_a})
        assert pub["ok"], pub

        assert post("/api/handover/units", {"code": name_a, "name": name_a})["ok"]
        assert post("/api/handover/units", {"code": name_b, "name": name_b})["ok"]

        key = f"http-key-{sx}"
        p1 = post("/api/handover/publish-requests",
                  {"report_id": rid, "unit": name_a, "idempotency_key": key})
        assert p1["ok"] and p1["receipt"]["receipt_no"], p1
        receipt = p1["receipt"]["receipt_no"]

        h = post("/api/handover/handovers",
                 {"bridge": bridge, "from_unit": name_a, "to_unit": name_b})
        assert h["ok"], h
        assert h["handover"]["conflict_count"] == 1

        todos = client.get(f"/api/handover/archive-todos?unit={name_b}").json()
        assert any(t["report_id"] == rid for t in todos["items"])
        view = client.get(f"/api/handover/reports/{rid}/authority").json()["authority_view"]
        assert view["pending_confirmations"][0]["unit_name"] == name_a
        assert view["closable_archive_units"][0]["name"] == name_b

        # 重试：同键
        p2 = post("/api/handover/publish-requests",
                  {"report_id": rid, "unit": name_a, "idempotency_key": key})
        assert p2["replayed"] is True
        assert p2["application"]["receipt_no"] == receipt
        # retry 端点
        rid_app = p1["application"]["id"]
        p3 = post(f"/api/handover/publish-requests/{rid_app}/retry", {})
        assert p3["ok"] and p3["application"]["receipt_no"] == receipt
        assert len(ho.list_applications(report_id=rid)) == 1

        # 资格分别查证
        v = client.get(f"/api/handover/verify?unit={name_b}&bridge={bridge}").json()["verification"]
        assert v["publish"]["eligible"] is True and v["archive"]["eligible"] is True
        va = client.get(f"/api/handover/verify?unit={name_a}&bridge={bridge}").json()["verification"]
        assert va["publish"]["eligible"] is False and va["archive"]["eligible"] is False

        # transfer 别名路径可用且与 handover 同源
        alias = client.get(f"/api/transfer/archive-todos?unit={name_b}").json()
        assert any(t["report_id"] == rid for t in alias["items"])

        # 发现入口、通用风格详情/动作兼容路由、transfer 根路径
        root = client.get("/api/handover").json()
        assert root["ok"] and root["counts"]["handovers"] >= 1
        ho_id = h["handover"]["id"]
        detail = client.get(f"/api/handover/{ho_id}").json()
        assert detail["ok"] and detail["entry"]["handover_no"] == h["handover"]["handover_no"]
        compat = post(f"/api/handover/{ho_id}/actions", {"action": "完成交接"})
        assert compat["ok"]
        transfer_root = client.get("/api/transfer").json()
        assert transfer_root["ok"] and transfer_root["module"] == "handover"
        # 静态段不会被兼容动态路由吞掉
        units = client.get("/api/handover/units").json()
        assert "items" in units

        # B 归档办结
        arc = post(f"/api/handover/reports/{rid}/archive", {"unit": name_b})
        assert arc["ok"], arc
        assert store.find("report_generate", rid)["status"] == "已归档"
