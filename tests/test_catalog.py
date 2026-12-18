import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from slicebug.cricut import catalog
from slicebug.exceptions import UserError

HEADER = "<tr>" + "".join(f"<th>{name}</th>" for name in catalog.HEADERS) + "</tr>"
ROW = "<tr><td>Test &amp; <b>paper</b></td><td>123</td><td>2x</td><td>Test blade</td></tr>"
START = "<h3>Cricut Maker 3 &amp; Cricut Maker 4</h3><table>" + HEADER


def article(html):
    return {
        "article": {
            "id": catalog.ARTICLE,
            "updated_at": "2026-12-16T21:21:10Z",
            "body": html,
        }
    }


class CatalogTests(unittest.TestCase):
    def test_select_model_and_preserve_duplicates(self):
        wrong = "<h3>Cricut Maker</h3><table>" + HEADER + ROW + "</table>"
        doc = article(wrong + START + ROW * 2 + "</table>" + wrong)
        data = catalog.parse_article(doc)
        self.assertEqual(
            data["rows"], [["Test & paper", "123", "2x", "Test blade"]] * 2
        )

    def test_reject_other_models_and_layout_changes(self):
        html = START + ROW + "</table>"
        for bad in (
            html.replace("Maker 3", "Maker 5"),
            html.replace("Cut Pressure", "Pressure"),
            html.replace("123", "invalid"),
            html.replace("2x", ""),
            html.replace("</table>", ""),
        ):
            with self.assertRaises(UserError):
                catalog.parse_article(article(bad))

    @patch("http.client.HTTPSConnection")
    def test_offline_read_and_failed_updates(self, connect):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(UserError):
                catalog.load(root)
            responses = []
            for code, count in [(200, 300), (403, 0), (200, 1)]:
                raw = json.dumps(article(START + ROW * count + "</table>")).encode()
                response = io.BytesIO(raw)
                response.status = code
                responses.append(response)
            connect.return_value.getresponse.side_effect = responses
            data = catalog.sync(root)
            connect.assert_called_once_with("help.cricut.com", timeout=20)
            self.assertEqual(len(data["rows"]), 300)
            self.assertEqual(catalog.load(root), data)
            self.assertEqual(connect.call_count, 1)
            for _ in range(2):
                with self.assertRaises(UserError):
                    catalog.sync(root)
                self.assertEqual(catalog.load(root), data)
            self.assertEqual(catalog.catalog_path(root).stat().st_mode & 0o777, 0o600)
