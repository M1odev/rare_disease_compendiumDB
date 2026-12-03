import tempfile
import unittest
from pathlib import Path

from pdfrw import PdfReader

from main import IMAGE_DIR, TEMPLATE_SPECS, LayoutError, Region, _image_geometry, _validate_region, render_pdf


class LayoutTests(unittest.TestCase):
    def test_long_unbroken_words_wrap_without_overflow(self):
        from main import _wrapped_lines

        lines = _wrapped_lines("supercalifragilisticexpialidocious", "Helvetica", 10, 70)
        self.assertGreater(len(lines), 1)
        self.assertTrue(all(line for line in lines))

    def test_text_rejects_unreadable_overflow(self):
        from main import Region, draw_fitted_text

        with self.assertRaises(LayoutError):
            draw_fitted_text(
                None,
                "This deliberately excessive copy cannot fit in a tiny region.",
                Region(0, 0, 20, 10, 10, 11, 2, 9),
            )

    def test_all_template_specs_render_inside_their_page(self):
        content = {
            "Title": "Marfan Syndrome",
            "Fact": "A genetic condition that affects connective tissue throughout the body.",
            "Step_1": "Early signs may appear during childhood and need careful evaluation.",
            "Step_2": "Symptoms can change over time and affect several body systems.",
            "Step_3": "Regular monitoring helps identify complications and guide treatment.",
            "Step_4": "A coordinated care team supports long-term health and wellbeing.",
            "Symptoms": "Common symptoms vary and may affect several body systems.",
            "Treatment": "Treatment is individualized and may include regular monitoring.",
            "Complications": "Complications can be reduced with early specialist care.",
            "Diagnosis": "Diagnosis combines clinical assessment, family history, and testing.",
            "What_is": "A genetic condition affecting connective tissue and body structure.",
            "Prevalence_and_Incidence": "It is uncommon and may be inherited in families.",
            "Symptoms_and_Progression": "Symptoms vary widely and can change over a person’s lifetime.",
            "Causes_and_Mechanism": "Changes in a gene affect the structure or function of connective tissue.",
            "Treatment_Options": "Care may include monitoring, medicines, procedures, and supportive therapies.",
            "Diagnostic_Biomarkers": "Diagnosis uses clinical findings, family history, and targeted genetic testing.",
            "Treatment_and_Modern_Advances": "Research continues to improve diagnosis, monitoring, and treatment options.",
            "About_the_Patient_Alliance_Member_Org": "Patient organizations provide education, support, and connections to care.",
        }
        designs = {
            "template_A4.pdf": {"template": "template_A4.pdf", "overlay_hex": "#DDEBF0", "images": []},
            "factsheetIndoUSRaretemplate.pdf": {
                "template": "factsheetIndoUSRaretemplate.pdf",
                "overlay_hex": "#DDEBF0",
                "images": [],
            },
            "Patient Journey.pdf": {
                "template": "Patient Journey.pdf",
                "overlay_hex": "#DDEBF0",
                "images": [
                    {"filename": "BrainLateral0001.png"},
                    {"filename": "HumanHeart0001.png"},
                    {"filename": "HumanLiver0001.png"},
                    {"filename": "HumanLungs0001.png"},
                ],
            },
            "largeImageTemplateWithIcons.pdf": {
                "template": "largeImageTemplateWithIcons.pdf",
                "overlay_hex": "#DDEBF0",
                "images": [{"filename": "Mitochondria0001.png"}],
                "image_label": "MITOCHONDRIA",
            },
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            for name, design in designs.items():
                output = Path(temp_dir) / name
                render_pdf("Marfan Syndrome", design, content, output)
                reader = PdfReader(str(output))
                self.assertEqual(len(reader.pages), 1)
                self.assertEqual(len(reader.pages[0].MediaBox), 4)
                self.assertTrue(output.stat().st_size > 0)

    def test_image_library_is_present(self):
        self.assertTrue(any(IMAGE_DIR.glob("*.png")))

    def test_cover_geometry_fills_and_crops_image_slot(self):
        region = Region(965, 1200, 265, 285)
        x, y, width, height = _image_geometry(1000, 100, region, "cover")
        self.assertEqual(height, region.height)
        self.assertGreater(width, region.width)
        self.assertLess(x, region.x)
        self.assertGreater(x + width, region.x + region.width)

    def test_contain_geometry_stays_inside_image_slot(self):
        region = Region(55, 275, 240, 145)
        x, y, width, height = _image_geometry(1000, 100, region, "contain")
        self.assertGreaterEqual(x, region.x)
        self.assertGreaterEqual(y, region.y)
        self.assertLessEqual(x + width, region.x + region.width)
        self.assertLessEqual(y + height, region.y + region.height)

    def test_region_outside_page_is_rejected(self):
        with self.assertRaises(LayoutError):
            _validate_region(Region(0, 450, 10, 30), 351.75, 472.5, "bad")


if __name__ == "__main__":
    unittest.main()
