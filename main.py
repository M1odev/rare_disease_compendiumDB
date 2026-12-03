"""Generate rare-disease fact sheets from the PDF template library.

The workflow intentionally keeps geometry in code. The visual model chooses a
template, overlay, and image; deterministic regions keep generated text inside
the artwork's designed areas and make the output reproducible.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pdfrw import PdfReader
from pdfrw.buildxobj import pagexobj
from pdfrw.toreportlab import makerl
from PIL import Image
from reportlab.lib.colors import HexColor
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas

from scrape import scrape_page


ROOT = Path(__file__).resolve().parent
TEMPLATE_DIR = ROOT / "templates"
IMAGE_DIR = ROOT / "images"
OUTPUT_DIR = ROOT / "fact_sheets"
IMAGE_CREDIT = "Illustration from NIAID NIH BioArt Source and Servier Medical Art"
OVERLAY_ALPHA = 0.16
MAX_CONTENT_ATTEMPTS = 3
CONTENT_LIMITS = {
    "Patient Journey.pdf": {"Title": (1, 5, 30), "Fact": (8, 18, 110), "Step": (10, 28, 180)},
    "largeImageTemplateWithIcons.pdf": {"Title": (2, 8, 60), "Fact": (8, 18, 90), "Section": (12, 28, 170)},
    "legacy": {"Title": (2, 80, 140), "Body": (25, 70, 420)},
}

LEGACY_KEYS = (
    "Title",
    "What_is",
    "Prevalence_and_Incidence",
    "Symptoms_and_Progression",
    "Causes_and_Mechanism",
    "Treatment_Options",
    "Diagnostic_Biomarkers",
    "Treatment_and_Modern_Advances",
    "About_the_Patient_Alliance_Member_Org",
)


@dataclass(frozen=True)
class Region:
    x: float
    y: float
    width: float
    height: float
    font_size: float = 10.5
    leading: float = 12
    padding: float = 6
    min_font_size: float = 8
    align: str = "left"
    valign: str = "top"


@dataclass(frozen=True)
class TemplateSpec:
    filename: str
    sections: tuple[str, ...]
    regions: dict[str, Region]
    image_region: Region | None
    title_region: Region | None = None
    fact_region: Region | None = None
    image_regions: tuple[Region, ...] = ()
    image_fit: str = "contain"


def _legacy_regions() -> dict[str, Region]:
    content_x, right_x = 42, 402
    top = 985
    return {
        "What_is": Region(content_x, top - 135, 300, 135, 10.5, 12, 8, 7.5),
        "Prevalence_and_Incidence": Region(right_x, top - 135, 300, 135, 10.5, 12, 8, 7.5),
        "Symptoms_and_Progression": Region(content_x, top - 370, 300, 135, 10.5, 12, 8, 7.5),
        "Causes_and_Mechanism": Region(right_x, top - 370, 300, 135, 10.5, 12, 8, 7.5),
        "Treatment_Options": Region(content_x, top - 605, 300, 135, 10.5, 12, 8, 7.5),
        "Diagnostic_Biomarkers": Region(right_x, top - 605, 300, 135, 10.5, 12, 8, 7.5),
        "Treatment_and_Modern_Advances": Region(content_x, top - 840, 300, 135, 10.5, 12, 8, 7.5),
        "About_the_Patient_Alliance_Member_Org": Region(right_x, top - 840, 300, 135, 10.5, 12, 8, 7.5),
    }


TEMPLATE_SPECS = {
    "template_A4.pdf": TemplateSpec(
        "template_A4.pdf", LEGACY_KEYS[1:], _legacy_regions(), Region(402, 145, 300, 135)
    ),
    "factsheetIndoUSRaretemplate.pdf": TemplateSpec(
        "factsheetIndoUSRaretemplate.pdf",
        LEGACY_KEYS[1:],
        _legacy_regions(),
        Region(402, 145, 300, 135),
    ),
    "Patient Journey.pdf": TemplateSpec(
        "Patient Journey.pdf",
        ("Step_1", "Step_2", "Step_3", "Step_4"),
        {
            "Step_1": Region(120, 1407, 655, 190, 16, 20, 12, 12),
            "Step_2": Region(120, 1056, 655, 190, 16, 20, 12, 12),
            "Step_3": Region(120, 662, 655, 190, 16, 20, 12, 12),
            "Step_4": Region(120, 270, 655, 190, 16, 20, 12, 12),
        },
        None,
        Region(110, 1780, 580, 70, 22, 26, 10, 15, "center", "middle"),
        Region(110, 1715, 580, 60, 10, 12, 8, 8, "center", "middle"),
        (
            Region(974, 1370, 260, 264),
            Region(974, 1020, 260, 264),
            Region(974, 624, 260, 264),
            Region(974, 236, 260, 264),
        ),
        "cover",
    ),
    "largeImageTemplateWithIcons.pdf": TemplateSpec(
        "largeImageTemplateWithIcons.pdf",
        ("Symptoms", "Treatment", "Complications", "Diagnosis"),
        {
            "Symptoms": Region(22, 174, 145, 50, 6.2, 7.2, 3, 5.2),
            "Treatment": Region(180, 174, 145, 50, 6.2, 7.2, 3, 5.2),
            "Complications": Region(22, 87, 303, 48, 6.2, 7.2, 3, 5.2),
            "Diagnosis": Region(22, 26, 303, 45, 6.2, 7.2, 3, 5.2),
        },
        Region(55, 275, 240, 145),
        Region(20, 405, 250, 60, 15, 17, 6, 10),
        None,
    ),
}


class LayoutError(ValueError):
    """Raised when content cannot fit a template region."""


def _json_from_response(response: Any) -> dict[str, Any]:
    if isinstance(response, dict):
        content = response["choices"][0]["message"]["content"]
    else:
        content = response.choices[0].message.content
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content)
    content = str(content).strip()
    content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.IGNORECASE)
    try:
        value = json.loads(content)
    except json.JSONDecodeError as error:
        raise ValueError(f"AI returned invalid JSON: {content[:200]!r}") from error
    if not isinstance(value, dict):
        raise ValueError("AI response must be a JSON object")
    return value


def _data_url(path: Path) -> str:
    mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _image_label(filename: str) -> str:
    stem = Path(filename).stem.lower()
    labels = (
        ("brain", "BRAIN"),
        ("heart", "HEART"),
        ("liver", "LIVER"),
        ("lung", "LUNGS"),
        ("mitochond", "MITOCHONDRIA"),
        ("golgi", "GOLGI"),
        ("virus", "VIRUS"),
        ("antibody", "ANTIBODY"),
        ("dna", "DNA"),
        ("lysosom", "LYSOSOMES"),
        ("blood", "BLOOD"),
        ("squelette", "SKELETON"),
    )
    for token, label in labels:
        if token in stem:
            return label
    return re.sub(r"\d+", "", stem).replace("_", " ").strip().upper()


class _Chat:
    def __init__(self, api_key: str, server_url: str, timeout: int):
        self.api_key, self.server_url, self.timeout = api_key, server_url.rstrip("/"), timeout
        self.chat = self

    def send(self, **payload: Any) -> dict[str, Any]:
        from urllib.error import HTTPError, URLError
        from urllib.request import Request, urlopen
        request = Request(
            f"{self.server_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            detail = error.read(1000).decode("utf-8", errors="replace")
            raise RuntimeError(f"AI service returned HTTP {error.code}: {detail}") from error
        except URLError as error:
            raise RuntimeError(f"Could not reach the configured AI service: {error.reason}") from error


def _load_local_env() -> None:
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def _client() -> _Chat:
    _load_local_env()
    api_key = os.environ.get("API_KEY")
    if not api_key:
        raise RuntimeError("API_KEY is not configured in the environment")
    return _Chat(
        api_key,
        os.environ.get("AI_SERVER_URL", "https://ai.hackclub.com/proxy/v1"),
        int(os.environ.get("AI_TIMEOUT_MS", "120000")) / 1000,
    )


def choose_design(client: _Chat, disease: str, instructions: str = "") -> dict[str, Any]:
    """Ask a vision-capable model to select the design and local assets."""
    inventory = [{"filename": path.name, "data_url": _data_url(path)} for path in sorted(IMAGE_DIR.glob("*.png"))]
    non_legacy_templates = [
        name for name in TEMPLATE_SPECS
        if name not in {"template_A4.pdf", "factsheetIndoUSRaretemplate.pdf"}
    ]
    preferred_template = non_legacy_templates[
        int(hashlib.sha256(disease.encode("utf-8")).hexdigest(), 16) % len(non_legacy_templates)
    ]
    prompt = {
        "disease": disease,
        "user_layout_instructions": instructions,
        "preferred_template": preferred_template,
        "templates": [
            {"filename": spec.filename, "sections": spec.sections}
            for spec in TEMPLATE_SPECS.values()
        ],
        "image_library": [item["filename"] for item in inventory],
        "required_json": {
            "template": "one template filename",
            "overlay_hex": "#RRGGBB",
            "images": [{"filename": "library filename", "role": "hero or about"}],
            "image_label": "short uppercase label for the selected hero image",
        },
        "rules": [
            "Choose only the supplied template and image filenames.",
            f"Prefer {preferred_template}; use one of the other non-legacy templates "
            "only when its layout is clearly more suitable.",
            "Do not choose template_A4.pdf or factsheetIndoUSRaretemplate.pdf unless "
            "the disease genuinely cannot fit the preferred templates.",
            "Use a readable, restrained overlay color that preserves the artwork.",
            "Patient Journey.pdf has exactly four image slots, one beside each step. "
            "Choose exactly four images for it.",
            "Use no more than one image for templates without dedicated image slots.",
            "Return JSON only.",
        ],
    }
    # The data URLs let a vision model inspect the actual library artwork.
    content: list[dict[str, Any]] = [{"type": "text", "text": json.dumps(prompt)}]
    content.extend(
        {"type": "image_url", "image_url": {"url": item["data_url"]}} for item in inventory
    )
    response = client.chat.send(
        model=os.environ.get("AI_VISION_MODEL", "openai/gpt-4o-mini"),
        messages=[
            {"role": "system", "content": "You select visual assets for medical fact sheets. Return JSON only."},
            {"role": "user", "content": content},
        ],
        stream=False,
    )
    plan = _json_from_response(response)
    valid_templates = {spec.filename for spec in TEMPLATE_SPECS.values()}
    if plan.get("template") not in valid_templates:
        raise ValueError(f"AI selected an unknown template: {plan.get('template')!r}")
    if plan["template"] in {"template_A4.pdf", "factsheetIndoUSRaretemplate.pdf"}:
        plan["template"] = preferred_template
    valid_images = {path.name for path in IMAGE_DIR.glob("*.png")}
    for item in plan.get("images", []):
        if item.get("filename") not in valid_images:
            raise ValueError(f"AI selected an unknown image: {item.get('filename')!r}")
    if plan["template"] == "Patient Journey.pdf":
        chosen = {item["filename"] for item in plan.get("images", [])}
        for item in inventory:
            if len(plan.get("images", [])) >= 4:
                break
            if item["filename"] not in chosen:
                plan.setdefault("images", []).append(
                    {"filename": item["filename"], "role": "step"}
                )
                chosen.add(item["filename"])
        plan["images"] = plan.get("images", [])[:4]
    if plan["template"] == "largeImageTemplateWithIcons.pdf":
        image_label = str(plan.get("image_label", "")).strip().upper()
        if not image_label and plan.get("images"):
            image_label = _image_label(plan["images"][0]["filename"])
        if not image_label:
            raise ValueError("AI must provide image_label for the large image template")
        plan["image_label"] = image_label[:24]
    if not re.fullmatch(r"#[0-9A-Fa-f]{6}", str(plan.get("overlay_hex", ""))):
        raise ValueError("AI must return overlay_hex as #RRGGBB")
    return plan


def generate_content(client: _Chat, disease: str, member_org: str, org_data: str, spec: TemplateSpec, instructions: str = "", source_context: str = "") -> dict[str, str]:
    if spec.filename == "Patient Journey.pdf":
        keys = ("Title",) + spec.sections
        keys = keys + ("Fact",)
        instruction = (
            "Write the disease name only for Title, one short memorable disease fact for Fact, "
            "and four concise chronological patient-life stages keyed Step_1 through Step_4."
        )
    elif spec.filename == "largeImageTemplateWithIcons.pdf":
        keys = ("Title",) + spec.sections
        instruction = (
            "Write the disease name only for Title and concise sections keyed Symptoms, Treatment, "
            "Complications, and Diagnosis."
        )
    else:
        keys = LEGACY_KEYS
        instruction = "Use the existing fact-sheet sections and keep About_the_Patient_Alliance_Member_Org concise."
    title_instruction = (
        "Title must be the disease name only."
        if spec.filename in {"Patient Journey.pdf", "largeImageTemplateWithIcons.pdf"}
        else "Title must include a sensitive inspirational phrase, a newline, and the disease name."
    )
    response = client.chat.send(
        model=os.environ.get("AI_TEXT_MODEL", "anthropic/claude-haiku-5.5"),
        messages=[
            {
                "role": "system",
                "content": "Write medically responsible fact-sheet copy. Return JSON only, with no markdown fences.",
            },
            {
                "role": "user",
                "content": (
                    f"Disease: {disease}\nPatient organization: {member_org}\n"
                    f"Source website text: {org_data}\nDatabase source context: {source_context}\n"
                    f"User revision instructions (apply only when medically supportable): {instructions}\n{instruction}\n"
                    f"Return exactly these keys: {', '.join(keys)}. "
                    f"{title_instruction} "
                    f"{_content_limit_instruction(spec)} "
                    "Use plain text or short bullets."
                ),
            },
        ],
        stream=False,
    )
    content = _json_from_response(response)
    required = set(keys)
    missing = required - set(content)
    if missing:
        raise ValueError(f"AI content is missing keys: {', '.join(sorted(missing))}")
    normalized = {key: str(content[key]).strip() for key in keys}
    _validate_content_limits(spec, normalized)
    return normalized


def _content_limit_instruction(spec: TemplateSpec) -> str:
    if spec.filename == "Patient Journey.pdf":
        return (
            "Hard limits: Title maximum 5 words and 30 characters; Fact 8-18 words and 110 characters; "
            "each Step 10-28 words and 180 characters. Do not underfill these sections."
        )
    if spec.filename == "largeImageTemplateWithIcons.pdf":
        return (
            "Hard limits: Title 2-8 words and 60 characters; "
            "each Symptoms, Treatment, Complications, and Diagnosis section 12-28 words and 170 characters. "
            "Do not underfill these sections."
        )
    return (
        "Hard limits: Title 2-80 words and 140 characters; every body section 25-70 words and 420 characters. "
        "Do not underfill any section."
    )


def _validate_content_limits(spec: TemplateSpec, content: dict[str, str]) -> None:
    if spec.filename == "Patient Journey.pdf":
        limits = CONTENT_LIMITS[spec.filename]
        checks = [("Title", *limits["Title"]), ("Fact", *limits["Fact"])]
        checks.extend((key, *limits["Step"]) for key in spec.sections)
    elif spec.filename == "largeImageTemplateWithIcons.pdf":
        limits = CONTENT_LIMITS[spec.filename]
        checks = [("Title", *limits["Title"])]
        checks.extend((key, *limits["Section"]) for key in spec.sections)
    else:
        limits = CONTENT_LIMITS["legacy"]
        checks = [("Title", *limits["Title"])]
        checks.extend((key, *limits["Body"]) for key in spec.sections)
    violations = []
    for key, min_words, max_words, max_chars in checks:
        value = content.get(key, "")
        word_count = len(value.split())
        if word_count < min_words or len(value) > max_chars or word_count > max_words:
            violations.append(f"{key} ({len(value.split())} words/{len(value)} chars)")
    if violations:
        raise LayoutError("Content limits exceeded: " + ", ".join(violations))


def _wrapped_lines(text: str, font_name: str, size: float, width: float) -> list[str]:
    if width <= 0:
        raise LayoutError("Text region must have positive width")

    def split_word(word: str) -> list[str]:
        if stringWidth(word, font_name, size) <= width:
            return [word]
        chunks: list[str] = []
        chunk = ""
        for character in word:
            candidate = chunk + character
            if chunk and stringWidth(candidate, font_name, size) > width:
                chunks.append(chunk)
                chunk = character
            else:
                chunk = candidate
        if chunk:
            chunks.append(chunk)
        return chunks

    lines: list[str] = []
    for paragraph in str(text).splitlines() or [""]:
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        line = ""
        for word in words:
            for part in split_word(word):
                candidate = f"{line} {part}".strip()
                if stringWidth(candidate, font_name, size) <= width:
                    line = candidate
                else:
                    if line:
                        lines.append(line)
                    line = part
        if line:
            lines.append(line)
    return lines


def _validate_region(region: Region, page_width: float, page_height: float, name: str) -> None:
    if region.width <= 0 or region.height <= 0:
        raise LayoutError(f"{name} must have positive dimensions")
    if (
        region.x < 0
        or region.y < 0
        or region.x + region.width > page_width
        or region.y + region.height > page_height
    ):
        raise LayoutError(
            f"{name} ({region.x}, {region.y}, {region.width}, {region.height}) "
            f"falls outside page ({page_width}, {page_height})"
        )


def draw_fitted_text(
    canvas: Canvas,
    text: str,
    region: Region,
    color: str = "#164E63",
    font_name: str = "Helvetica",
) -> None:
    if not text or not str(text).strip():
        return
    content_width = region.width - (2 * region.padding)
    content_height = region.height - (2 * region.padding)
    if region.align not in {"left", "center", "right"} or region.valign not in {"top", "middle", "bottom"}:
        raise LayoutError("Text alignment must be left/center/right and top/middle/bottom")
    size = region.font_size
    while size >= region.min_font_size:
        lines = _wrapped_lines(text, font_name, size, content_width)
        leading = max(size + 1, region.leading * size / region.font_size)
        if len(lines) * leading <= content_height:
            canvas.saveState()
            clip = canvas.beginPath()
            clip.rect(region.x, region.y, region.width, region.height)
            canvas.clipPath(clip, stroke=0, fill=0)
            canvas.setFillColor(HexColor(color))
            canvas.setFont(font_name, size)
            used_height = len(lines) * leading
            if region.valign == "top":
                first_baseline = region.y + region.height - region.padding - leading
            elif region.valign == "middle":
                first_baseline = region.y + (region.height + used_height) / 2 - leading
            else:
                first_baseline = region.y + region.padding + used_height - leading
            for index, line in enumerate(lines):
                if region.align == "center":
                    x = region.x + region.width / 2
                    canvas.drawCentredString(x, first_baseline - leading * index, line)
                elif region.align == "right":
                    x = region.x + region.width - region.padding
                    canvas.drawRightString(x, first_baseline - leading * index, line)
                else:
                    x = region.x + region.padding
                    canvas.drawString(x, first_baseline - leading * index, line)
            canvas.restoreState()
            return
        size -= 0.5
    raise LayoutError(
        f"Text does not fit region at ({region.x}, {region.y}) while preserving "
        f"minimum font size {region.min_font_size}"
    )


def _image_geometry(
    source_width: float,
    source_height: float,
    region: Region,
    fit: str,
) -> tuple[float, float, float, float]:
    if source_width <= 0 or source_height <= 0:
        raise LayoutError("Image has invalid dimensions")
    if fit not in {"contain", "cover"}:
        raise LayoutError(f"Unknown image fit mode: {fit}")
    scale = (
        min(region.width / source_width, region.height / source_height)
        if fit == "contain"
        else max(region.width / source_width, region.height / source_height)
    )
    draw_width = source_width * scale
    draw_height = source_height * scale
    return (
        region.x + (region.width - draw_width) / 2,
        region.y + (region.height - draw_height) / 2,
        draw_width,
        draw_height,
    )


def _draw_image(canvas: Canvas, path: Path, region: Region, fit: str = "contain") -> None:
    with Image.open(path) as image:
        image.verify()
    with Image.open(path) as image:
        source_width, source_height = image.size
    x, y, draw_width, draw_height = _image_geometry(
        source_width, source_height, region, fit
    )
    if fit == "contain" and (
        x < region.x
        or y < region.y
        or x + draw_width > region.x + region.width
        or y + draw_height > region.y + region.height
    ):
        raise LayoutError(f"Image placement escaped slot for {path.name}")
    if fit == "cover":
        canvas.saveState()
        clip = canvas.beginPath()
        clip.rect(region.x, region.y, region.width, region.height)
        canvas.clipPath(clip, stroke=0, fill=0)
    canvas.drawImage(
        ImageReader(str(path)),
        x,
        y,
        width=draw_width,
        height=draw_height,
        preserveAspectRatio=True,
        mask="auto",
    )
    if fit == "cover":
        canvas.restoreState()


def _draw_image_label(canvas: Canvas, label: str) -> None:
    """Place a bold, angled label inside the template's small image callout."""
    center_x, center_y = 305, 447
    max_width = 76
    font_name = "Helvetica-Bold"
    size = 13
    while size > 7 and stringWidth(label, font_name, size) > max_width:
        size -= 0.5
    canvas.saveState()
    canvas.translate(center_x, center_y)
    canvas.rotate(8)
    canvas.setFillColor(HexColor("#0F4C5C"))
    canvas.setFont(font_name, size)
    canvas.drawCentredString(0, -size * 0.35, label)
    canvas.restoreState()


def render_pdf(disease: str, design: dict[str, Any], content: dict[str, str], output_path: Path) -> None:
    spec = TEMPLATE_SPECS[design["template"]]
    template = PdfReader(str(TEMPLATE_DIR / spec.filename), decompress=False).pages[0]
    media_box = [float(value) for value in template.MediaBox]
    width, height = media_box[2] - media_box[0], media_box[3] - media_box[1]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas = Canvas(str(output_path), pagesize=(width, height))
    canvas.doForm(makerl(canvas, pagexobj(template)))

    regions: list[tuple[str, Region]] = list(spec.regions.items())
    if spec.title_region:
        regions.append(("Title", spec.title_region))
    if spec.fact_region:
        regions.append(("Fact", spec.fact_region))
    if spec.image_region:
        regions.append(("Image", spec.image_region))
    regions.extend(
        (f"Image_{index + 1}", region)
        for index, region in enumerate(spec.image_regions)
    )
    for name, region in regions:
        _validate_region(region, width, height, name)

    canvas.saveState()
    canvas.setFillColor(HexColor(design["overlay_hex"]))
    if hasattr(canvas, "setFillAlpha"):
        canvas.setFillAlpha(OVERLAY_ALPHA)
    canvas.rect(0, 0, width, height, fill=1, stroke=0)
    canvas.restoreState()

    selected = design.get("images", [])
    legacy_template = spec.filename in {"template_A4.pdf", "factsheetIndoUSRaretemplate.pdf"}
    about_region = spec.regions.get("About_the_Patient_Alliance_Member_Org")
    if selected and legacy_template and about_region:
        canvas.saveState()
        canvas.setFillColor(HexColor("#FFFFFF"))
        canvas.rect(
            about_region.x,
            about_region.y,
            about_region.width,
            about_region.height,
            fill=1,
            stroke=0,
        )
        canvas.restoreState()
    image_regions = spec.image_regions or ((spec.image_region,) if spec.image_region else ())
    if image_regions and selected:
        if len(selected) > len(image_regions):
            raise LayoutError(
                f"{spec.filename} accepts at most {len(image_regions)} image(s), "
                f"received {len(selected)}"
            )
        for item, region in zip(selected, image_regions):
            _draw_image(canvas, IMAGE_DIR / item["filename"], region, spec.image_fit)
    elif selected and not image_regions:
        raise LayoutError(f"{spec.filename} does not have image regions")

    title_region = spec.title_region or Region(0, height - 90, width, 70, 25, 28)
    draw_fitted_text(
        canvas,
        content.get("Title", disease),
        title_region,
        "#0F4C5C",
        "Helvetica-Bold",
    )
    if spec.filename == "largeImageTemplateWithIcons.pdf" and selected:
        _draw_image_label(
            canvas,
            str(design.get("image_label") or _image_label(selected[0]["filename"])),
        )
    if spec.fact_region and "Fact" in content:
        draw_fitted_text(canvas, content["Fact"], spec.fact_region, "#164E63")
    for key, region in spec.regions.items():
        if (
            selected
            and legacy_template
            and key == "About_the_Patient_Alliance_Member_Org"
        ):
            continue
        if key in content:
            draw_fitted_text(canvas, content[key], region)
    if selected:
        credit = Region(8, 8, width - 16, 16, 6, 7, 2, 5)
        draw_fitted_text(canvas, IMAGE_CREDIT, credit, "#164E63")
    canvas.save()


def _read_row(row_number: int) -> tuple[str, str, str]:
    with (ROOT / "alliance_data.csv").open(newline="", encoding="utf-8") as file:
        rows = list(csv.reader(file))
    if row_number < 0:
        raise ValueError("--row must be zero or greater")
    try:
        row = rows[row_number + 1]
    except IndexError as error:
        raise ValueError(
            f"--row {row_number} is out of range; available disease rows: 0-{len(rows) - 2}"
        ) from error
    if len(row) < 4:
        raise ValueError(f"CSV row {row_number} must contain organization, disease, code, and website")
    return row[1], row[0], row[3]


def generate_fact_sheet(
    disease: str,
    member_org: str = "",
    org_data: str = "",
    output_path: Path | None = None,
    instructions: str = "",
    source_context: str = "",
) -> Path:
    client = _client()
    print("Requesting template, color, and image recommendation...", flush=True)
    design = choose_design(client, disease, instructions)
    print(f"Template selected: {design['template']}", flush=True)
    spec = TEMPLATE_SPECS[design["template"]]
    output = output_path or OUTPUT_DIR / f"{disease}.pdf"
    output.parent.mkdir(parents=True, exist_ok=True)
    last_error: Exception | None = None
    for attempt in range(1, MAX_CONTENT_ATTEMPTS + 1):
        print(f"Requesting fact-sheet text (attempt {attempt}/{MAX_CONTENT_ATTEMPTS})...", flush=True)
        try:
            content = generate_content(client, disease, member_org, org_data, spec, instructions, source_context)
            print("Fact-sheet text received. Rendering PDF...", flush=True)
            render_pdf(disease, design, content, output)
            print(f"PDF complete: {output}", flush=True)
            return output
        except (LayoutError, ValueError) as error:
            last_error = error
            if attempt == MAX_CONTENT_ATTEMPTS:
                break
            print(f"Generation attempt failed: {error}. Retrying immediately...", flush=True)
    raise RuntimeError(
        f"Generation failed after {MAX_CONTENT_ATTEMPTS} attempts: {last_error}"
    ) from last_error


def generate(row_number: int = 29) -> Path:
    print(f"Request received: generating disease row {row_number}", flush=True)
    disease, member_org, url = _read_row(row_number)
    print(f"Disease: {disease}", flush=True)
    print("Requesting organization source material...", flush=True)
    org_data = scrape_page(url)
    print("Source material received.", flush=True)
    return generate_fact_sheet(disease, member_org, org_data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate a rare-disease fact sheet PDF")
    parser.add_argument("--row", type=int, default=19, help="0-based disease row (header excluded)")
    args = parser.parse_args()
    try:
        generate(args.row)
    except Exception as error:
        parser.exit(1, f"Generation failed: {error}\n")
