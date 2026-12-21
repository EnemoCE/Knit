# SPDX-License-Identifier: AGPL-3.0-only
"""Install Knit assets using Chainlit's public logo and favicon paths."""
from pathlib import Path
from shutil import copyfile
from xml.etree import ElementTree as ET


def install(public):
    assets = Path(__file__).parent
    public.mkdir(exist_ok=True, parents=True)
    copyfile(assets / "help.md", public.parent / "chainlit_ru-Knit.md")
    svg = (assets / "knit.svg").read_text(encoding="utf-8")
    (public / "logo_light.svg").write_text(svg, encoding="utf-8")
    dark = svg.replace("#171B27", "#F5F6FA").replace("#655CEA", "#9289FF").replace("#00AE99", "#23CCB3")
    (public / "logo_dark.svg").write_text(dark, encoding="utf-8")
    root = ET.fromstring(svg)
    root.remove(root.find("./*[@id='wordmark']"))
    root.set("viewBox", "0 0 64 64")
    ET.ElementTree(root).write(public / "favicon.svg", encoding="utf-8")
