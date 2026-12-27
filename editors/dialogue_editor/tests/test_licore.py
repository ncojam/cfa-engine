import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PROJECT = os.path.abspath(os.path.join(ROOT, "..", "..", "project"))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import licore
import stcore


class LicoreAndGraphicsBuildTest(unittest.TestCase):
    def test_project_maps_have_tilesets(self):
        maps = {m["tmx"]: m["tileset"] for m in stcore.list_maps(PROJECT)}
        self.assertEqual(maps.get("map-01.tmx"), "mts-10.bmp")
        self.assertEqual(maps.get("map-forest.tmx"), "mts-forest.bmp")
        self.assertEqual(maps.get("map-library.tmx"), "mts-library.bmp")
        self.assertEqual(maps.get("map-home.tmx"), "mts-11.bmp")

    def test_graphics_build_and_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "images"))
            os.makedirs(os.path.join(tmp, "resources"))
            with open(os.path.join(tmp, "resources", "map-a.tmx"), "w") as f:
                f.write("<map/>")
            with open(os.path.join(tmp, "graphics_build.sh"), "w") as f:
                f.write('"$TMX2INCL" bct ../images/mts-a.bmp ../resources/map-a.tmx gr_a\n')
            maps = stcore.list_maps(tmp)
            self.assertEqual(maps, [{"tmx": "map-a.tmx", "tileset": "mts-a.bmp"}])

    def test_parse_validate_roundtrip_on_project(self):
        with open(os.path.join(PROJECT, "src", "gfx", "light_profiles.cpp"), encoding="utf-8") as f:
            lp = f.read()
        with open(os.path.join(PROJECT, "src", "gfx", "time_weather_manager.cpp"), encoding="utf-8") as f:
            tw = f.read()

        m = licore.parse(lp, tw)
        self.assertEqual(licore.validate(m), [])
        self.assertIn("street", m)
        self.assertIn("witch", m)
        self.assertIn("library", m)
        self.assertEqual(len(m["library"]), 2)

        lp2, tw2 = licore.generate_all(m, tw)
        self.assertEqual(tw2, tw)

        # Modify street, witch, library and check roundtrip
        m["street"]["atmCloudy"][3]["r"] = -2
        m["street"]["stormAtm"][0]["c"] = 18
        m["witch"]["gradMax"] = 64
        m["witch"]["hi"][2]["r"] = 29
        m["library"][1]["wb"] = 27
        m["library"][1]["gradMax"] = 52
        self.assertEqual(licore.validate(m), [])

        lp3, tw3 = licore.generate_all(m, tw)
        m3 = licore.parse(lp3, tw3)
        self.assertEqual(m3["street"]["atmCloudy"][3]["r"], -2)
        self.assertEqual(m3["street"]["stormAtm"][0]["c"], 18)
        self.assertEqual(m3["witch"]["gradMax"], 64)
        self.assertEqual(m3["witch"]["hi"][2]["r"], 29)
        self.assertEqual(m3["library"][1]["wb"], 27)
        self.assertEqual(m3["library"][1]["gradMax"], 52)

    def test_validation_rejects_bad_values(self):
        with open(os.path.join(PROJECT, "src", "gfx", "light_profiles.cpp"), encoding="utf-8") as f:
            lp = f.read()
        with open(os.path.join(PROJECT, "src", "gfx", "time_weather_manager.cpp"), encoding="utf-8") as f:
            tw = f.read()
        m = licore.parse(lp, tw)
        m["street"]["atm"][0]["s"] = 0
        m["witch"]["gradMax"] = 200
        m["library"][0]["wr"] = 40
        errs = licore.validate(m)
        self.assertTrue(any(".s=" in e for e in errs))
        self.assertTrue(any("gradMax" in e for e in errs))
        self.assertTrue(any(".wr=" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
