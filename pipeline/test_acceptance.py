import json
from pathlib import Path
import shutil
import tempfile
import unittest

from acceptance import ROOT, check, destinations


class Acceptance(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run_dir = Path(temp.name)
        self.scene = self.run_dir / "site/scenes/test-house"
        fixture = ROOT / "viewer/public/scenes/test-house"
        self.scene.mkdir(parents=True)
        for name in ("manifest.json", "nav.bin", "pois.json"):
            shutil.copyfile(fixture / name, self.scene / name)

    def test_same_name_on_two_floors_counts_separately(self):
        (self.scene / "place_names.json").write_text(json.dumps([
            {"name": "Entrance", "floor": i} for i in (0, 1)]))
        problems = []
        places = destinations(self.scene, [{"name": "Ground"}, {"name": "First"}], problems)
        self.assertEqual(places["matched"], 1)
        self.assertEqual(places["missing"], ["First: entrance"])

    def test_stale_site_with_good_routes_is_rejected(self):
        stage = self.run_dir / "stage/public/scenes/test-house"
        shutil.copytree(self.scene, stage)
        (stage / "scene.ply").write_bytes(b"new model")
        (self.scene / "scene.ply").write_bytes(b"old model")
        (self.run_dir / "report.json").write_text('{"published":false,"problems":["landing"]}')
        result = check(self.scene, self.run_dir)
        self.assertEqual(result["routes"]["reached"], 42)
        self.assertIn("landing", result["problems"])
        self.assertTrue(any("disagree on scene.ply" in msg for msg in result["problems"]))
        self.assertTrue(any("did not publish" in msg for msg in result["problems"]))

    def test_unpinned_export_still_checks_walking(self):
        (self.scene / "pois.json").unlink()
        result = check(self.scene, self.run_dir)
        self.assertIn("walk", result)
        self.assertNotIn("routes", result)
        self.assertTrue(any("pois.json" in msg for msg in result["problems"]))

    def test_routes_can_pass_while_doors_still_need_review(self):
        path = self.scene / "pois.json"
        pins = json.loads(path.read_text(encoding="utf-8"))
        pins[0]["capture_mark"] = "R01-1"
        path.write_text(json.dumps(pins))
        (self.scene / "plan_fit.json").write_text(json.dumps({"floors": [
            {"floor": "GF", "floor_index": 0, "ambiguous": True, "places": [{"id": pins[1]["id"]}]}]}))
        report = check(self.scene, self.run_dir)
        self.assertEqual(report["routes"]["reached"], 42)
        self.assertEqual(len(report["routes"]["doorsToCheck"]), 2)
        self.assertTrue(any("Confirm the name and doorway" in msg for msg in report["problems"]))
        for pin in pins[:2]:
            pin["door_review"] = {k: pin[k] for k in ("name", "floor", "position", "capture_mark") if k in pin}
        path.write_text(json.dumps(pins))
        self.assertEqual(check(self.scene, self.run_dir)["routes"]["doorsToCheck"], [])
        pins[0]["name"] = "Other entrance"
        path.write_text(json.dumps(pins))
        self.assertEqual(check(self.scene, self.run_dir)["routes"]["doorsToCheck"][0]["name"], "Other entrance")


if __name__ == "__main__":
    unittest.main()
