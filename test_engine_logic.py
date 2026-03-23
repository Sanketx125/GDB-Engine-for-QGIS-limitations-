import os
import unittest

from gdb_engine.gdb_engine import GDBEngine


SAMPLE_GDB = (
    r"s:\SoftWare\GDB reader\AMRUT2.0_NEW_GDB12-9-25.gdb"
    r"\AMRUT2.0_NEW_GDB12-9-25.gdb"
)


@unittest.skipUnless(os.path.isdir(SAMPLE_GDB), "Sample GDB not available")
class EngineLogicTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.engine = GDBEngine(SAMPLE_GDB)

    def test_domain_metadata_is_deduplicated_and_consistent(self):
        self.assertEqual(len(self.engine.all_domains), len(self.engine.all_domains_meta))

        meta = self.engine.get_domain_meta("Footprint_Industrial_Subclass")
        self.assertIsNotNone(meta)
        self.assertEqual(
            [item["code"] for item in meta["coded_values"][:3]],
            [code for code, _label in list(
                self.engine.all_domains["Footprint_Industrial_Subclass"].items())[:3]],
        )

    def test_layer_matching_handles_aliases_and_project_labels(self):
        domain_name = self.engine.get_domain_for_field(
            "Building_Footprint", "Building_Footprint", "Sub_Class")
        self.assertEqual(domain_name, "Footprint_Educatioal_Subclass")

        self.assertIsNotNone(self.engine.get_cascade_data("Building_Footprint"))
        self.assertIsNotNone(
            self.engine.get_cascade_data(
                "AMRUT2.0_NEW_GDB12-9-25 -- BuildingFootprint"))

    def test_batch_domain_remap_updates_fields_and_subtypes(self):
        clone = GDBEngine(SAMPLE_GDB)
        clone.remap_domain_references({
            "Footprint_Educatioal_Subclass": "RenamedDomain",
        })

        self.assertEqual(
            clone.get_domain_for_field("BuildingFootprint", "BuildingFootprint", "Sub_Class"),
            "RenamedDomain",
        )

        cascade = clone.get_cascade_data("BuildingFootprint")
        self.assertEqual(
            cascade["dependent_field_domains"]["Sub_Class"]["5"],
            "RenamedDomain",
        )

    def test_spatial_domain_is_not_collapsed_to_32bit_window(self):
        expected_min_widths = {
            "BuildingFootprint": 1_000_000,
            "Road_Poly": 1_000_000,
            "ULU_POLY": 1_000_000,
            "Water_NW_Pnt": 1_000_000,
        }
        for layer_name, min_width in expected_min_widths.items():
            bounds = self.engine.get_spatial_domain(layer_name)
            self.assertIsNotNone(bounds, layer_name)
            self.assertGreater(bounds["xmax"] - bounds["xmin"], min_width, layer_name)
            self.assertGreater(bounds["ymax"] - bounds["ymin"], min_width, layer_name)

    def test_xml_crs_overrides_gdal_for_problem_layers(self):
        self.assertIn("GEOGCS", self.engine.get_layer_crs_wkt("BuildingFootprint"))
        self.assertIn("GEOGCS", self.engine.get_layer_crs_wkt("Road_Poly"))
        self.assertIn("PROJCS", self.engine.get_layer_crs_wkt("ULU_POLY"))


if __name__ == "__main__":
    unittest.main()
