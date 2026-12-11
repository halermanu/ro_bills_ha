"""Validate manifest, HACS metadata, translation key parity, and services.yaml."""

from __future__ import annotations

import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
COMP_DIR = ROOT / "custom_components" / "ro_bills"


def _collect_keys(obj: dict, prefix: str = "") -> set[str]:
    keys: set[str] = set()
    for k, v in obj.items():
        path = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            keys.update(_collect_keys(v, path))
        else:
            keys.add(path)
    return keys


class TestManifestsAndTranslations(unittest.TestCase):
    def test_manifest_and_hacs_json(self) -> None:
        manifest = json.loads((COMP_DIR / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["domain"], "ro_bills")
        self.assertTrue(manifest["config_flow"])
        self.assertIn("pypdf>=5.0.0", manifest["requirements"])
        self.assertIn("segno>=1.6.1", manifest["requirements"])

        hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
        self.assertEqual(hacs["name"], "RO Bills")

    def test_translation_key_parity(self) -> None:
        strings = json.loads((COMP_DIR / "strings.json").read_text(encoding="utf-8"))
        en = json.loads((COMP_DIR / "translations" / "en.json").read_text(encoding="utf-8"))
        ro = json.loads((COMP_DIR / "translations" / "ro.json").read_text(encoding="utf-8"))

        strings_keys = _collect_keys(strings)
        en_keys = _collect_keys(en)
        ro_keys = _collect_keys(ro)

        self.assertEqual(strings_keys, en_keys)
        self.assertEqual(strings_keys, ro_keys)

    def test_services_yaml_contains_all_services(self) -> None:
        content = (COMP_DIR / "services.yaml").read_text(encoding="utf-8")
        for svc in (
            "refresh_all:",
            "mark_bill_paid:",
            "add_manual_bill:",
            "delete_bill:",
            "update_payment_profile:",
            "submit_hidroelectrica_reading:",
        ):
            self.assertIn(svc, content)


if __name__ == "__main__":
    unittest.main()
