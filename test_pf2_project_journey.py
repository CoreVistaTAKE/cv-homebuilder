import hashlib
import importlib
import json
import os
import sys
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from unittest.mock import patch


os.environ.setdefault("CVHB_HELP_MODE", "1")
sys.path.insert(0, os.path.dirname(__file__))
main = importlib.import_module("main")


def _complete_synthetic_job(project_id: str) -> dict:
    job = {
        "job_id": f"{project_id}-recruitment",
        "company_name": "架空サンプル福祉法人",
        "title": "生活支援スタッフ",
        "employment_type": "正社員",
        "workplace": "東京都架空市サンプル町1-2-3",
        "workplace_change_scope": "法人の定める事業所",
        "job_description": "生活支援、記録、日中活動の補助を行います。",
        "job_change_scope": "法人の定める業務",
        "salary_note": "月給200,000円から",
        "salary_breakdown": "基本給180,000円、処遇改善手当20,000円",
        "working_hours": "9:00-18:00",
        "break_time": "60分",
        "holidays": "週休2日",
        "trial_period": "3か月",
        "social_insurance": "法定通り加入",
        "passive_smoking_policy": "屋内禁煙",
        "application_method": "応募フォームから応募",
        "contract_period_type": "no_fixed_term",
        "ai_draft_used": False,
        "mobile_preview_checked_at": "2026-08-08T21:00:00+09:00",
        "last_public_check_at": "2026-08-08T21:05:00+09:00",
    }
    job["public_check"] = main.pf2_public_check_job(job)
    return job


class PageFlowAIProjectJourneyTest(unittest.TestCase):
    def test_sales_ready_diagnostics_has_no_filesystem_side_effects(self):
        with tempfile.TemporaryDirectory(prefix="pf2-wave35-diagnostics-") as tmp:
            root = Path(tmp)
            store_path = root / "store" / "projects.json"
            export_dir = root / "exports"
            with patch.dict(os.environ, {
                "PF2_LOCAL_STORE_PATH": str(store_path),
                "PF2_LOCAL_EXPORT_DIR": str(export_dir),
                "CVHB_HELP_MODE": "1",
            }, clear=False):
                result = main.pf2_sales_ready_zip_diagnostics()
                self.assertTrue(result["all_zip_bundles_valid"])
                self.assertEqual(result["project_count"], 3)
                self.assertFalse(store_path.exists())
                self.assertFalse(export_dir.exists())

    def test_create_edit_export_reload_and_restore(self):
        with tempfile.TemporaryDirectory(prefix="pf2-wave35-") as tmp:
            root = Path(tmp)
            store_path = root / "store" / "projects.json"
            export_dir = root / "exports"
            env = {
                "PF2_LOCAL_STORE_PATH": str(store_path),
                "PF2_LOCAL_EXPORT_DIR": str(export_dir),
                "CVHB_HELP_MODE": "1",
            }
            with patch.dict(os.environ, env, clear=False):
                project = main.pf2_local_create_project("架空案件 Wave35")
                project["data"]["step2"].update({
                    "company_name": "架空サンプル福祉法人",
                    "catch_copy": "地域とともに、安心して働ける場所をつくります。",
                    "email": "contact@example.test",
                    "phone": "03-0000-0000",
                    "address": "東京都架空市サンプル町1-2-3",
                    "site_url": "https://example.test/",
                })
                project["data"]["publish"] = {"public_site_url": "https://example.test/"}
                job = _complete_synthetic_job(project["project_id"])
                self.assertEqual(job["public_check"]["blocks"], [])

                project = main.pf2_apply_job_to_project(project, job)
                project = main.pf2_append_audit_log(
                    project,
                    "wave35_project_created",
                    target_type="project",
                    target_id=project["project_id"],
                    metadata={"data_class": "synthetic"},
                )
                main.pf2_local_save_project(project)

                reloaded = main.pf2_local_get_project(project["project_id"])
                self.assertIsNotNone(reloaded)
                self.assertEqual(reloaded["data"]["step2"]["company_name"], "架空サンプル福祉法人")

                reloaded_job = main.pf2_job_from_project(reloaded, job["job_id"])
                reloaded_job["title"] = "生活支援スタッフ（更新版）"
                reloaded_job["public_check"] = main.pf2_public_check_job(reloaded_job)
                edited = main.pf2_apply_job_to_project(reloaded, reloaded_job)
                main.pf2_local_save_project(edited)
                edited_again = main.pf2_local_get_project(project["project_id"])
                self.assertEqual(
                    main.pf2_job_from_project(edited_again, job["job_id"])["title"],
                    "生活支援スタッフ（更新版）",
                )

                job_export = main.pf2_local_export_project(edited_again, job["job_id"])
                homepage_export = main.pf2_local_export_homepage_project(job_export["project"])
                self.assertTrue(job_export["ok"])
                self.assertTrue(homepage_export["ok"])

                job_validation = main.pf2_validate_public_zip_bundle(
                    job_export["zip_bytes"], job_export["project"], export_type="zip_pack"
                )
                homepage_validation = main.pf2_validate_public_zip_bundle(
                    homepage_export["zip_bytes"], homepage_export["project"], export_type="homepage_zip_pack"
                )
                self.assertTrue(job_validation["ok"], job_validation)
                self.assertTrue(homepage_validation["ok"], homepage_validation)
                self.assertTrue(Path(job_export["zip_path"]).is_relative_to(export_dir))
                self.assertTrue(Path(homepage_export["zip_path"]).is_relative_to(export_dir))
                self.assertIsNone(main.pf2_safe_export_member_path("../escape.txt"))

                with zipfile.ZipFile(BytesIO(job_export["zip_bytes"])) as archive:
                    names = archive.namelist()
                    self.assertTrue(names)
                    self.assertFalse(any(name.startswith(("/", "\\")) or ".." in Path(name).parts for name in names))
                    combined = b"".join(archive.read(name) for name in names if not name.endswith("/"))
                    for marker in (b"sk_live_", b"sk_test_", b"AKIA", b"BEGIN PRIVATE KEY"):
                        self.assertNotIn(marker, combined)

                store_before = store_path.read_bytes()
                store_sha256 = hashlib.sha256(store_before).hexdigest()
                json.loads(store_before.decode("utf-8"))
                store_path.write_text("{broken", encoding="utf-8")
                self.assertEqual(main.pf2_local_load_store()["projects"], {})
                store_path.write_bytes(store_before)
                restored = main.pf2_local_get_project(project["project_id"])
                self.assertEqual(hashlib.sha256(store_path.read_bytes()).hexdigest(), store_sha256)
                self.assertEqual(
                    main.pf2_job_from_project(restored, job["job_id"])["title"],
                    "生活支援スタッフ（更新版）",
                )
                extension = main.pf2_ensure_extension(restored)
                self.assertGreaterEqual(len(extension["export_history"]), 2)
                self.assertTrue(any(row.get("action") == "wave35_project_created" for row in extension["audit_logs"]))


if __name__ == "__main__":
    unittest.main()
