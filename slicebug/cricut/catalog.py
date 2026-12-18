"""Offline reference table from Cricut's public Maker 3 material guide."""

import http.client
import json
import re
from contextlib import closing
from html.parser import HTMLParser
from pathlib import Path

from slicebug.cricut.bridge_settings import atomic_write
from slicebug.exceptions import UserError

ARTICLE = 360009504773
MAX_BODY = 4 * 1024 * 1024
HEADERS = ["Material Name", "Cut Pressure", "Multi-Cut", "Blade Type"]
MODEL = "Cricut Maker 3 & Cricut Maker 4"


class _Table(HTMLParser):
    def __init__(self):
        super().__init__()
        self.wanted = self.active = self.complete = False
        self.text = []
        self.row = []
        self.rows = []

    def handle_starttag(self, tag, attrs):
        if tag in ("h3", "td", "th"):
            self.text = []
        if tag == "table":
            self.active = self.wanted and not self.complete
            self.wanted = False
        if tag == "tr":
            self.row = []

    def handle_data(self, data):
        self.text.append(data)

    def handle_endtag(self, tag):
        if tag == "h3":
            self.wanted = " ".join("".join(self.text).split()) == MODEL
        elif self.active:
            if tag in ("td", "th"):
                self.row.append(" ".join("".join(self.text).split()))
            elif tag == "tr":
                self.rows.append(self.row)
            elif tag == "table":
                self.active = False
                self.complete = True


def _validate(data):
    if not isinstance(data, dict) or data.get("model") != MODEL:
        raise UserError("Unexpected material catalog.")
    date = data.get("updated")
    if not isinstance(date, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", date):
        raise UserError("Missing publication date.")
    rows = data.get("rows")
    if not isinstance(rows, list) or not rows:
        raise UserError("Empty Maker 3 table.")
    for row in rows:
        if (
            not isinstance(row, list)
            or len(row) != 4
            or not all(
                isinstance(c, str) and c and c.isprintable() and len(c) <= 300
                for c in row
            )
            or not re.fullmatch("[0-9]{1,5}", row[1])
            or not re.fullmatch(r"Off|[1-9][0-9]?[xX]", row[2])
        ):
            raise UserError("Unexpected Maker 3 material row.")
    return data


def parse_article(doc):
    article = doc.get("article") if isinstance(doc, dict) else None
    if (
        not isinstance(article, dict)
        or article.get("id") != ARTICLE
        or not isinstance(article.get("body"), str)
    ):
        raise UserError("Unexpected Cricut guide response.")
    table = _Table()
    table.feed(article["body"])
    table.close()
    if not table.complete or not table.rows or table.rows[0] != HEADERS:
        raise UserError("Could not identify the Maker 3 table in Cricut's guide.")
    return _validate(
        {
            "model": MODEL,
            "updated": str(article.get("updated_at"))[:10],
            "rows": table.rows[1:],
        }
    )


def _read(stream):
    raw = stream.read(MAX_BODY + 1)
    if len(raw) > MAX_BODY:
        raise UserError("Catalog exceeds size limit.")
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise UserError("Invalid catalog data.") from None


def catalog_path(root):
    return Path(root).expanduser() / "maker3-reference.json"


def sync(root):
    try:
        with closing(
            http.client.HTTPSConnection("help.cricut.com", timeout=20)
        ) as conn:
            conn.request(
                "GET",
                f"/api/v2/help_center/en-us/articles/{ARTICLE}.json",
                headers={"Accept": "application/json"},
            )
            with conn.getresponse() as response:
                if response.status != 200:
                    raise UserError(
                        f"Cricut guide request failed (HTTP {response.status})."
                    )
                data = parse_article(_read(response))
    except (OSError, http.client.HTTPException):
        raise UserError("Could not download Cricut's material guide.") from None
    # Guard against a truncated or reorganized article being accepted as a full catalog.
    if len(data["rows"]) < 200:
        raise UserError("Incomplete Maker 3 catalog. Existing cache kept.")
    atomic_write(catalog_path(root), json.dumps(data, ensure_ascii=False).encode())
    return data


def load(root):
    try:
        with catalog_path(root).open("rb") as stream:
            return _validate(_read(stream))
    except FileNotFoundError:
        raise UserError(
            "No cached Maker 3 table. Run slicebug catalog --sync."
        ) from None
