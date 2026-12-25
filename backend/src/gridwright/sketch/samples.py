"""Sample single-line diagrams for training and evaluation, fetched from Wikimedia Commons.

The list is curated by hand from ``Category:One-line diagrams`` (and two public-domain US engineering
drawings): only power-network SLDs (substations, busbar schemes, feeders), not house wiring or UPS
block diagrams. Every file carries its own free licence; ``SOURCES.json`` beside the images records
the licence, author and page of each one, which reuse requires.

Commons asks for an identifying User-Agent and a modest request rate, so calls are spaced by 1.5 s
and a 429 waits for ``Retry-After``. SVG and TIFF originals are fetched as Commons-rendered PNG/JPEG
thumbnails because the reader takes PNG, JPEG, WebP or PDF only.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx

from gridwright.core.logging import get_logger

log = get_logger(__name__)

API = "https://commons.wikimedia.org/w/api.php"
SOURCES = "SOURCES.json"
RENDER_WIDTH = 2400
_DIRECT = (".png", ".jpg", ".jpeg", ".webp")
_TAG = re.compile(r"<[^>]+>")

COMMONS_SLDS: tuple[str, ...] = (
    # Photos and scans of real substation drawings
    "110kV substation wiring.JPG",
    "35kV substation.JPG",
    "Distribution substation wiring.JPG",
    "Схема электрических соединеий ПС Шестакова.JPG",
    "Schema Unifilare Cabina Primaria.png",
    "Impianto 1 UNIFILARE.jpg",
    "Example of switching diagram.JPG",
    "One-line diagram for dummies.JPG",
    "Single-line wiring diagram.JPG",
    "Electrical Upgrade of the High Voltage Distribution System North and South Substation Composite "
    "Single Line Diagram, May 22, 1989 - DPLA - 43445ce2bbdd47ba279fef24f2ea8a60.tiff",
    "Electrical Upgrade of the High Voltage Distribution System Building 130 Substation Single Line "
    "Diagrams & Electrical Plan, March 1988 - DPLA - e735067f5f6eea752eb75c9e3a23041a.tiff",
    # Busbar arrangements
    "Barrasimple.png",
    "Barrapartida.png",
    "Barratransferencia.png",
    "Doblebarra.png",
    "Barra Anillo.png",
    "Interruptorymedio.png",
    "Non sectional system of busbar.svg",
    "Sectional system of busbar.svg",
    "Sectional system of busbar with bypass system of busbar.svg",
    "Moscow 500kv ring scheme.svg",
    # Substations, feeders and distribution networks
    "One-line diagram.svg",
    "Electric substation without high voltage switchgear.svg",
    "Radial Networks.svg",
    "Spot Network.svg",
    "American Distribution System.svg",
    "European Distribution System.svg",
    "Unifilar-cademia.png",
    "WikiIPSA.png",
    "Feeder oneLine GFM GFL1.drawio.png",
    "Beispiel Werksnetz Lichtbogenofen.svg",
    "Overlapping zones of electrical protection.svg",
    "Time-graded co-ordination.svg",
    "Anwendungsgebiete von Leistungsschaltern.svg",
)


@dataclass
class Sample:
    file: str
    title: str
    page: str
    licence: str
    author: str
    original: str


class _Commons:
    def __init__(self, user_agent: str, delay_s: float = 1.5) -> None:
        self.client = httpx.Client(headers={"User-Agent": user_agent}, timeout=60, follow_redirects=True)
        self.delay = delay_s

    def get(self, url: str, **params: Any) -> httpx.Response:
        for _ in range(5):
            r = self.client.get(url, params=params or None)
            if r.status_code in (429, 503):
                wait = float(r.headers.get("retry-after") or 30)
                log.warning("commons_rate_limited", wait_s=wait)
                time.sleep(wait)
                continue
            r.raise_for_status()
            time.sleep(self.delay)
            return r
        raise RuntimeError(f"Wikimedia Commons kept refusing {url}")

    def info(self, titles: list[str]) -> dict[str, dict[str, Any]]:
        r = self.get(
            API, action="query", format="json", prop="imageinfo", iiprop="url|extmetadata|mime",
            iiurlwidth=RENDER_WIDTH, titles="|".join(f"File:{t}" for t in titles),
        )  # fmt: skip
        query = r.json()["query"]
        names = {n["to"]: n["from"] for n in query.get("normalized", [])}
        out = {}
        for page in query["pages"].values():
            if "imageinfo" in page:
                out[names.get(page["title"], page["title"]).removeprefix("File:")] = page["imageinfo"][0]
        return out


def _meta(info: dict[str, Any], key: str) -> str:
    return _TAG.sub("", info.get("extmetadata", {}).get(key, {}).get("value", "")).strip()


def _safe_name(title: str, ext: str) -> str:
    stem = re.sub(r"[^\w.-]+", "_", title.rsplit(".", 1)[0]).strip("_")[:80]
    return f"{stem}{ext}"


def fetch_commons_slds(
    dest: Path, user_agent: str, titles: tuple[str, ...] = COMMONS_SLDS, *, overwrite: bool = False
) -> list[Sample]:
    """Download the curated SLDs into ``dest`` and (re)write ``dest/SOURCES.json``. Existing files are kept."""
    dest.mkdir(parents=True, exist_ok=True)
    commons = _Commons(user_agent)
    samples: list[Sample] = []
    for i in range(0, len(titles), 20):
        batch = list(titles[i : i + 20])
        infos = commons.info(batch)
        for title in batch:
            info = infos.get(title)
            if info is None:
                log.warning("commons_missing", title=title)
                continue
            direct = title.lower().endswith(_DIRECT)
            url = info["url"] if direct else info.get("thumburl", "")
            ext = Path(url.split("?")[0]).suffix.lower()
            if ext not in _DIRECT:
                log.warning("commons_unsupported", title=title, url=url)
                continue
            name = _safe_name(title, ".jpg" if ext == ".jpeg" else ext)
            target = dest / name
            if overwrite or not target.exists():
                target.write_bytes(commons.get(url).content)
                log.info("commons_saved", file=name)
            licence = _meta(info, "LicenseShortName") or "see page"
            author = _meta(info, "Artist") or "unknown"
            samples.append(Sample(name, title, info["descriptionurl"], licence, author, info["url"]))
    (dest / SOURCES).write_text(
        json.dumps(
            {"source": "Wikimedia Commons", "files": [asdict(s) for s in samples]},
            indent=1,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return samples
