"""移动查验包场景测试：

覆盖任务描述的完整链路：
- 已签收污染案件导出移动查验包（整改单 + 办理回执 + 已核照片）；
- 号码相同的另案图不得混入，出具清单冻结签收人与证据快照；
- 下载期间迟到补交整改后照片，不修改此前清单；
- 交付的单个 ZIP 无网可开、成套一致；
- 整改督办消费查验包办理换班复核：未同步→等待，已到达待核→补验待办；
- 复核结果给出待核材料与实际采用的案件编号。
"""
from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def fresh_db_path(tag: str) -> str:
    db_path = tempfile.mktemp(suffix=f"_{tag}.sqlite3")
    Path(db_path).unlink(missing_ok=True)
    os.environ["WORKBENCH_DB"] = db_path
    import app.store as sm

    sm.store.path = Path(db_path)
    sm.store.__init__()
    return db_path


class TestMobilePackExclusionAndFreeze(unittest.TestCase):
    """查验包归集范围、同号另案排除与出具快照冻结。"""

    @classmethod
    def setUpClass(cls):
        fresh_db_path("mip_exclude")
        from app.services.mobile_pack import MobilePackService

        cls.svc = MobilePackService()

    def test_01_build_contains_only_this_case_chain(self):
        """POLL-0005(id=5) 的包只含 RECT-0005、RECV-0002、PHOT-0006/0007。"""
        manifest, msg = self.svc.build_package(5, issued_by="赵巡护", receiver="王河长")
        self.assertIsNotNone(manifest, msg)
        self.assertIn("已出具", msg)
        self.assertEqual(manifest["case"]["case_id"], 5)
        self.assertEqual(manifest["case"]["case_no"], "POLL-0005")
        self.assertEqual(manifest["case_signer"], "王河长")
        codes = [(m["kind"], m["code"]) for m in manifest["materials"]]
        self.assertIn(("rectify_order", "RECT-0005"), codes)
        self.assertIn(("handling_receipt", "RECV-0002"), codes)
        self.assertIn(("evidence_photo", "PHOT-0006"), codes)
        self.assertIn(("evidence_photo", "PHOT-0007"), codes)
        self.assertEqual(manifest["material_count"], 4)
        # 同号码另案图 PHOT-0008 不得作为材料入包
        self.assertNotIn("PHOT-0008", [m["code"] for m in manifest["materials"]])
        excluded_codes = [e["code"] for e in manifest["excluded_materials"]]
        self.assertIn("PHOT-0008", excluded_codes)
        decoy = next(e for e in manifest["excluded_materials"] if e["code"] == "PHOT-0008")
        self.assertEqual(decoy["reason"], "same_number_linked_other_case")
        self.assertIn(6, decoy["linked_case_ids"])
        # 清单带哈希与 schema
        self.assertTrue(manifest["manifest_sha256"])
        self.assertEqual(len(manifest["manifest_sha256"]), 64)

    def test_02_zip_is_single_offline_complete_file(self):
        """ZIP 内有 manifest、离线 HTML 查验书、单据与证据 SVG、校验和。"""
        manifest, _ = self.svc.build_package("POLL-0005")
        data = self.svc.render_package_zip(manifest)
        self.assertTrue(data[:2] == b"PK")
        zf = zipfile.ZipFile(io.BytesIO(data))
        self.assertIsNone(zf.testzip())
        names = zf.namelist()
        self.assertIn("manifest.json", names)
        self.assertIn("查验包说明.html", names)
        self.assertIn("checksums.sha256", names)
        self.assertIn("documents/整改单_RECT-0005.html", names)
        self.assertIn("documents/办理回执_RECV-0002.json", names)
        self.assertIn("evidence/PHOT-0006_6.svg", names)
        self.assertIn("evidence/PHOT-0007_7.svg", names)
        # 另案图没有任何证据文件成员
        self.assertFalse(any("PHOT-0008" in n and n.startswith("evidence/") for n in names))
        overview = zf.read("查验包说明.html").decode("utf-8")
        self.assertIn("王河长", overview)
        self.assertIn(manifest["package_id"], overview)
        self.assertIn("POLL-0005", overview)
        # 完全自包含：查验书不引用任何外部 http(s) 资源
        self.assertNotIn("http://", overview)
        self.assertNotIn("https://", overview)
        # manifest 成员与冻结清单一致
        bundled = json.loads(zf.read("manifest.json").decode("utf-8"))
        self.assertEqual(bundled["manifest_sha256"], manifest["manifest_sha256"])
        # 写到磁盘再打开，模拟手机拿到的完整文件
        with tempfile.TemporaryDirectory() as tmp:
            pack_path = Path(tmp) / f"{manifest['package_id']}.zip"
            pack_path.write_bytes(data)
            with zipfile.ZipFile(pack_path) as reopened:
                self.assertIn("查验包说明.html", reopened.namelist())

    def test_03_late_photo_after_download_keeps_manifest_frozen(self):
        """下载字节已取得后迟到补交照片：已取文件与台账清单都不被修改。"""
        manifest, _ = self.svc.build_package(5)
        downloaded = self.svc.render_package_zip(manifest)  # 手机已取的完整材料
        old_hash = manifest["manifest_sha256"]
        old_codes = [m["code"] for m in manifest["materials"]]

        late, msg = self.svc.submit_late_photo(
            5,
            {"图片描述": "迟到补交：整改后复测照片"},
            package_id=manifest["package_id"],
            sync_state="synced",
            submitted_by="赵巡护",
        )
        self.assertIsNotNone(late, msg)
        late_code = late["photo"]["登记编号"]
        self.assertNotIn(late_code, old_codes)
        self.assertEqual(late["todo"]["待办类型"], "补验")
        self.assertEqual(late["todo"]["关联照片id"], late["photo"]["id"])

        # 手机已下载的那份 ZIP 仍是旧清单，不含迟到照片证据
        zf = zipfile.ZipFile(io.BytesIO(downloaded))
        old_bundle = json.loads(zf.read("manifest.json").decode("utf-8"))
        self.assertEqual([m["code"] for m in old_bundle["materials"]], old_codes)
        self.assertEqual(old_bundle["manifest_sha256"], old_hash)
        self.assertFalse(any(late_code in n for n in zf.namelist()))

        # 服务器台账中的冻结清单哈希不变
        refetched = self.svc.get_package(manifest["package_id"])
        self.assertEqual(refetched["manifest_sha256"], old_hash)
        self.assertEqual(refetched["material_count"], 4)
        self.assertNotIn(late_code, [m["code"] for m in refetched["materials"]])

    def test_04_json_bundle_format_complete(self):
        manifest, _ = self.svc.build_package(5)
        raw = self.svc.render_bundle_json(manifest)
        parsed = json.loads(raw.decode("utf-8"))
        self.assertEqual(parsed["package_id"], manifest["package_id"])
        self.assertEqual(len(parsed["materials"]), 4)


class TestShiftReviewRouting(unittest.TestCase):
    """整改督办消费查验包的换班复核路由。"""

    @classmethod
    def setUpClass(cls):
        from app.services.mobile_pack import MobilePackService

        cls._svc_cls = MobilePackService

    def setUp(self):
        # 每个用例独立数据库，避免不同分支的迟到照片互相干扰
        fresh_db_path("mip_review_method")
        self.svc = self._svc_cls()

    def test_01_review_passed_when_no_late_evidence(self):
        manifest, _ = self.svc.build_package(5, receiver="王河长")
        result, msg = self.svc.shift_review({"package_id": manifest["package_id"], "reviewer": "王河长"})
        self.assertIsNotNone(result, msg)
        self.assertTrue(result["ok"])
        self.assertEqual(result["decision"], "review_passed")
        self.assertFalse(result["should_wait"])
        self.assertEqual(result["pending_materials"], [])
        self.assertEqual(result["adopted_case_id"], 5)
        self.assertEqual(result["adopted_case_no"], "POLL-0005")
        self.assertEqual(result["rectify_no"], "RECT-0005")
        self.assertTrue(result["package_consistent"])
        self.assertEqual(result["routing"]["action"], "none")

    def test_02_wait_when_late_evidence_not_synced(self):
        """补交请求已到达但证据仍未同步：应明确等待，并指出待核材料与案件编号。"""
        manifest, _ = self.svc.build_package(5)
        late, _ = self.svc.submit_late_photo(
            5, {"图片描述": "整改后照片（尚在同步队列）"},
            package_id=manifest["package_id"], sync_state="pending",
        )
        result, msg = self.svc.shift_review({"package_id": manifest["package_id"], "reviewer": "王河长"})
        self.assertIsNotNone(result, msg)
        self.assertEqual(result["decision"], "waiting_sync")
        self.assertTrue(result["should_wait"])
        self.assertEqual(result["routing"]["action"], "wait")
        pending_codes = [m["code"] for m in result["pending_materials"]]
        self.assertIn(late["photo"]["登记编号"], pending_codes)
        pending = result["pending_materials"][0]
        self.assertEqual(pending["sync_state"], "待同步")
        # 实际采用的案件编号必须是查验包锁定的本案
        self.assertEqual(result["adopted_case_no"], "POLL-0005")
        self.assertEqual(result["adopted_case_id"], 5)
        self.assertIn("等待", result["decision_label"])

    def test_03_route_arrived_pending_evidence_to_supplement_todo(self):
        """已到达但待核的迟到照片 → 另一条补验待办；补验后复核可通过。"""
        manifest, _ = self.svc.build_package(5)
        late, _ = self.svc.submit_late_photo(
            5, {"图片描述": "整改后照片（已到达待核）"},
            package_id=manifest["package_id"], sync_state="synced",
        )
        result, msg = self.svc.shift_review({"package_id": manifest["package_id"], "reviewer": "王河长"})
        self.assertEqual(result["decision"], "routed_supplement")
        self.assertFalse(result["should_wait"])
        self.assertEqual(result["routing"]["action"], "supplement_todo")
        self.assertIn(late["photo"]["登记编号"], [m["code"] for m in result["pending_materials"]])
        self.assertTrue(result["routing"]["todo_codes"])
        todo_code = result["routing"]["todo_codes"][0]
        self.assertEqual(result["routing"]["path"], "/inspection_todo")

        # 通过另一条待办完成补验
        done, vmsg = self.svc.verify_supplement(todo_code, reviewer="王河长", note="现场核验合格")
        self.assertIsNotNone(done, vmsg)
        self.assertEqual(done["todo"]["status"], "已完成")
        self.assertEqual(done["photo"]["核验状态"], "已核")

        # 再次从整改督办提交同一查验包复核：无待核材料 → 通过；原包清单仍未变
        again, _ = self.svc.shift_review({"package_id": manifest["package_id"], "reviewer": "王河长"})
        self.assertEqual(again["decision"], "review_passed")
        self.assertEqual(again["pending_materials"], [])
        refetched = self.svc.get_package(manifest["package_id"])
        self.assertEqual(refetched["material_count"], 4)
        self.assertEqual(refetched["manifest_sha256"], manifest["manifest_sha256"])

    def test_04_shift_review_requires_package_id(self):
        result, msg = self.svc.shift_review({"reviewer": "王河长"})
        self.assertIsNone(result)
        self.assertIn("package_id", msg)

    def test_05_case_status_lists_pending_material(self):
        manifest, _ = self.svc.build_package(5)
        late, _ = self.svc.submit_late_photo(5, {"图片描述": "状态轮询用照片"}, package_id=manifest["package_id"])
        status, msg = self.svc.case_status(5)
        self.assertIsNotNone(status, msg)
        self.assertEqual(status["case_no"], "POLL-0005")
        self.assertIn(late["photo"]["登记编号"], [m["code"] for m in status["pending_materials"]])
        self.assertEqual(status["latest_package"]["package_id"], manifest["package_id"])


class TestDuplicateCaseNumber(unittest.TestCase):
    """两个案件共用同一编号时，按案件ID精确归集并报告实际采用编号。"""

    @classmethod
    def setUpClass(cls):
        fresh_db_path("mip_dup")
        from app.store import store as sm_store
        from app.services.mobile_pack import MobilePackService

        cls.store = sm_store
        cls.svc = MobilePackService()
        with sm_store.edit("pollution"):
            rows = sm_store.rows("pollution")
            rows.extend([
                {"id": 101, "status": "已确认", "pending": False, "abnormal": False,
                 "事件描述": "同号案件A（签收方张河长）", "发现位置": "河岸A点",
                 "污染类型": "工业废水", "紧急程度": "中", "登记编号": "DUP-009",
                 "负责人": "赵巡护", "签收人": "张河长", "签收时间": "2026-12-01 08:00:00",
                 "生效版本": "v1.0", "备注说明": "重复编号测试-本案A"},
                {"id": 102, "status": "已确认", "pending": False, "abnormal": False,
                 "事件描述": "同号案件B（另案）", "发现位置": "河岸B点",
                 "污染类型": "污水渗漏", "紧急程度": "低", "登记编号": "DUP-009",
                 "负责人": "李监测", "签收人": "李监测", "签收时间": "2026-12-01 09:00:00",
                 "生效版本": "v1.0", "备注说明": "重复编号测试-另案B"},
            ])
        with sm_store.edit("rectify"):
            sm_store.rows("rectify").append({
                "id": 101, "status": "待确认", "pending": True, "abnormal": False,
                "整改事项": "A案整改", "责任单位": "甲局", "整改期限": "2026-12-10",
                "验收结果": "待验收", "登记编号": "RECT-DUP-1", "负责人": "张河长",
                "生效版本": "v1.0", "案件编号": "DUP-009", "备注说明": "A案整改单",
            })
        with sm_store.edit("case_receipt"):
            sm_store.rows("case_receipt").append({
                "id": 101, "status": "已确认", "pending": False, "abnormal": False,
                "回执编号": "RECV-DUP-1", "案件编号": "DUP-009", "整改单编号": "RECT-DUP-1",
                "回执类型": "整改办理回执", "办理单位": "甲局", "办理人": "周明",
                "签收人": "张河长", "出具时间": "2026-12-01 10:00:00", "办理结果": "A案办理完成",
                "登记编号": "RECV-DUP-1", "负责人": "张河长", "生效版本": "v1.0", "备注说明": "A案回执",
            })
        with sm_store.edit("photo"):
            sm_store.rows("photo").extend([
                {"id": 101, "status": "已确认", "pending": False, "abnormal": False,
                 "拍摄位置": "河岸A点", "拍摄时间": "2026-12-01", "图片描述": "A案已核照片",
                 "分类标签": "污染事件", "登记编号": "PHOT-DUP-A", "负责人": "赵巡护",
                 "生效版本": "v1.0", "案件编号": "DUP-009", "核验状态": "已核",
                 "备注说明": "A案证据"},
                {"id": 102, "status": "已确认", "pending": False, "abnormal": False,
                 "拍摄位置": "河岸B点", "拍摄时间": "2026-12-01", "图片描述": "B案同号照片",
                 "分类标签": "污染事件", "登记编号": "PHOT-DUP-B", "负责人": "李监测",
                 "生效版本": "v1.0", "案件编号": "DUP-009", "核验状态": "已核",
                 "备注说明": "B案证据，号码与A相同"},
            ])
        sm_store.link_ref("pollution", 101, "rectify", 101, "auto_rectify")
        sm_store.link_ref("pollution", 101, "case_receipt", 101, "case_receipt")
        sm_store.link_ref("pollution", 101, "photo", 101, "photo_of_pollution")
        sm_store.link_ref("pollution", 102, "photo", 102, "photo_of_pollution")

    def test_01_resolve_number_prefers_signed(self):
        case, candidates = self.svc.resolve_case("DUP-009")
        self.assertIsNotNone(case)
        self.assertEqual(case["id"], 101)
        self.assertEqual(len(candidates), 2)

    def test_02_package_by_id_keeps_only_adopted_case(self):
        manifest, msg = self.svc.build_package(101)
        self.assertIsNotNone(manifest, msg)
        codes = [m["code"] for m in manifest["materials"]]
        self.assertIn("RECT-DUP-1", codes)
        self.assertIn("RECV-DUP-1", codes)
        self.assertIn("PHOT-DUP-A", codes)
        self.assertNotIn("PHOT-DUP-B", codes)
        decoy = next(e for e in manifest["excluded_materials"] if e["code"] == "PHOT-DUP-B")
        self.assertEqual(decoy["reason"], "same_number_linked_other_case")

    def test_03_review_reports_adopted_number_and_id(self):
        manifest, _ = self.svc.build_package(101)
        result, msg = self.svc.shift_review({"package_id": manifest["package_id"]})
        self.assertIsNotNone(result, msg)
        self.assertEqual(result["adopted_case_id"], 101)
        self.assertEqual(result["adopted_case_no"], "DUP-009")
        self.assertEqual(result["decision"], "review_passed")


class TestInspectionTodoGenericAction(unittest.TestCase):
    """工作台通用动作入口「完成补验」：不得嵌套写事务死锁，且回写照片已核。"""

    @classmethod
    def setUpClass(cls):
        fresh_db_path("mip_todo_action")
        from app.services.mobile_pack import MobilePackService
        from app.services.inspection_todo import InspectionTodoService

        cls.pack_svc = MobilePackService()
        cls.todo_svc = InspectionTodoService()

    def test_01_generic_complete_supplement_action(self):
        manifest, _ = self.pack_svc.build_package(5)
        late, _ = self.pack_svc.submit_late_photo(
            5, {"图片描述": "工作台补验按钮用照片"}, package_id=manifest["package_id"])
        todo_id = late["todo"]["id"]
        entry, message = self.todo_svc.run_action(todo_id, "完成补验")
        self.assertIsNotNone(entry, message)
        self.assertEqual(entry["status"], "已完成")
        self.assertFalse(entry["pending"])
        from app.store import store

        photo = store.find("photo", int(late["photo"]["id"]))
        self.assertEqual(photo["核验状态"], "已核")
        self.assertEqual(photo["status"], "已确认")
        # 原查验包清单依旧冻结
        refetched = self.pack_svc.get_package(manifest["package_id"])
        self.assertEqual(refetched["material_count"], 4)


class TestMobilePackHttp(unittest.TestCase):
    """通过真实 uvicorn + HTTP 验证路由、ZIP 下载与端到端时序。"""

    @classmethod
    def setUpClass(cls):
        try:
            import uvicorn  # noqa: F401
            import fastapi  # noqa: F401
        except ImportError:
            raise unittest.SkipTest("当前解释器未安装 uvicorn/fastapi，跳过 HTTP 集成测试")
        cls.db_path = fresh_db_path("mip_http")
        cls.port = cls._free_port()
        cls.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app",
             "--host", "127.0.0.1", "--port", str(cls.port), "--log-level", "warning"],
            cwd=str(Path(__file__).resolve().parents[1]),
            env={**os.environ, "WORKBENCH_DB": cls.db_path, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        cls.base = f"http://127.0.0.1:{cls.port}"
        deadline = time.time() + 25
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"{cls.base}/api/health", timeout=2) as resp:
                    if resp.status == 200:
                        return
            except Exception:
                if cls.proc.poll() is not None:
                    out = cls.proc.stderr.read().decode("utf-8", "ignore") if cls.proc.stderr else ""
                    raise RuntimeError(f"uvicorn 提前退出：{out}")
                time.sleep(0.3)
        raise RuntimeError("uvicorn 启动超时")

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "proc") and cls.proc.poll() is None:
            cls.proc.terminate()
            try:
                cls.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                cls.proc.kill()
                cls.proc.wait(timeout=10)
        Path(cls.db_path).unlink(missing_ok=True)
        for suffix in ("-wal", "-shm"):
            Path(cls.db_path + suffix).unlink(missing_ok=True)

    @staticmethod
    def _free_port() -> int:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    def _request(self, method: str, path: str, body: dict | None = None, raw: bool = False):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"{self.base}{path}", data=data, method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = resp.read()
            if raw:
                headers = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, headers, payload
            return resp.status, json.loads(payload.decode("utf-8"))

    def test_http_full_scenario(self):
        # 1. 出具查验包
        status, built = self._request("POST", "/api/mobile-pack/cases/5/build",
                                      {"issued_by": "赵巡护", "receiver": "王河长"})
        self.assertEqual(status, 200)
        pid = built["package_id"]
        self.assertEqual(built["adopted_case_no"] if "adopted_case_no" in built else built["case"]["case_no"], "POLL-0005")
        self.assertEqual(built["case"]["case_id"], 5)

        # 2. 下载 ZIP（带下载窗口延迟参数也应可用）
        status, headers, blob = self._request(
            "GET", f"/api/mobile-pack/packages/{pid}/download?delay_ms=200", raw=True)
        self.assertEqual(status, 200)
        self.assertIn("application/zip", headers.get("content-type", ""))
        self.assertTrue(blob[:2] == b"PK")
        zf = zipfile.ZipFile(io.BytesIO(blob))
        self.assertIn("查验包说明.html", zf.namelist())

        # 3. 下载期间迟到补交（与下载请求并发的语义由冻结快照保证）
        status, late = self._request("POST", "/api/mobile-pack/cases/5/late-photos",
                                     {"package_id": pid, "sync_state": "synced",
                                      "values": {"图片描述": "HTTP 场景迟到整改照片"}})
        self.assertEqual(status, 200)
        late_code = late["photo"]["登记编号"]

        # 4. 别名路由可达
        status, aliased = self._request("GET", f"/api/inspection-pack/packages/{pid}")
        self.assertEqual(status, 200)
        self.assertEqual(aliased["package_id"], pid)

        # 5. 恢复联网后从整改督办提交换班复核
        status, review = self._request("POST", "/api/mobile-pack/shift-review",
                                       {"package_id": pid, "reviewer": "王河长"})
        self.assertEqual(status, 200)
        self.assertEqual(review["adopted_case_no"], "POLL-0005")
        self.assertIn(late_code, [m["code"] for m in review["pending_materials"]])
        self.assertEqual(review["decision"], "routed_supplement")
        self.assertEqual(review["routing"]["action"], "supplement_todo")

        # 6. 整改单别名入口同样可用
        status, review2 = self._request("POST", "/api/rectify/5/shift-review",
                                         {"package_id": pid, "reviewer": "王河长"})
        self.assertEqual(status, 200)
        self.assertEqual(review2["rectify_id"], 5)

        # 7. 补验后复核通过，且下载的旧包仍是冻结清单
        todo_code = review["routing"]["todo_codes"][0]
        status, verified = self._request("POST", f"/api/mobile-pack/todos/{todo_code}/verify",
                                         {"reviewer": "王河长"})
        self.assertEqual(status, 200)
        status, review3 = self._request("POST", "/api/mobile-pack/shift-review",
                                          {"package_id": pid, "reviewer": "王河长"})
        self.assertEqual(review3["decision"], "review_passed")
        status, _, old_blob = self._request("GET", f"/api/mobile-pack/packages/{pid}/download", raw=True)
        old_zf = zipfile.ZipFile(io.BytesIO(old_blob))
        old_manifest = json.loads(old_zf.read("manifest.json").decode("utf-8"))
        self.assertNotIn(late_code, [m["code"] for m in old_manifest["materials"]])

    def test_http_missing_package_returns_404(self):
        try:
            self._request("GET", "/api/mobile-pack/packages/MIP-NOPE/download")
            self.fail("应当 404")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 404)

    def test_http_compatibility_aliases(self):
        # 多套路径前缀与短下载路径、按案件取包入口均可用
        status, built = self._request("GET", "/api/mobile-pack/cases/5/package")
        self.assertEqual(status, 200)
        pid = built["package_id"]
        for prefix in ("/api/mobile_pack", "/api/inspection-pack", "/api/evidence-pack", "/api/mobile-inspection"):
            status, data = self._request("GET", f"{prefix}/packages/{pid}")
            self.assertEqual(status, 200, prefix)
            self.assertEqual(data["package_id"], pid, prefix)
        status, headers, blob = self._request("GET", f"/api/mobile-pack/{pid}/download", raw=True)
        self.assertEqual(status, 200)
        self.assertIn("application/zip", headers.get("content-type", ""))
        self.assertTrue(blob[:2] == b"PK")
        # 兼容服务模块可导入且类别名指向同一实现
        from app.services.mobile_pack import MobilePackService
        from app.services.inspection_pack import InspectionPackService
        from app.services.evidence_pack import EvidencePackService
        self.assertIs(InspectionPackService, MobilePackService)
        self.assertIs(EvidencePackService, MobilePackService)
        self.assertTrue(hasattr(MobilePackService, "build_inspection_pack"))
        self.assertTrue(hasattr(MobilePackService, "create_package"))


if __name__ == "__main__":
    unittest.main()
