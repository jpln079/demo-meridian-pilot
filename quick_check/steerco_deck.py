#!/usr/bin/env python3
"""Build the weekly steering pack as a .pptx from the spec that quick_check.py writes.

  steerco_deck.py steerco_deck_spec.json OUT.pptx

Needs python-pptx (pip install python-pptx). The .pptx opens in PowerPoint, and becomes a
Google Slides deck when it is uploaded to Drive with conversion switched on.
"""
import json
import sys

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

FONT = "Arial"
INK = "1F2937"
ALIGN = {"START": PP_ALIGN.LEFT, "END": PP_ALIGN.RIGHT, "CENTER": PP_ALIGN.CENTER}


def rgb(h):
    return RGBColor.from_string(h.lstrip("#").upper())


def style_run(run, el, bold=None, color=None):
    f = run.font
    f.name = FONT
    f.size = Pt(el.get("size", 14))
    f.bold = el.get("bold", False) if bold is None else bold
    f.color.rgb = rgb(color or el.get("color", INK))


def bullet(par):
    pPr = par._p.get_or_add_pPr()
    pPr.set("marL", "285750")
    pPr.set("indent", "-285750")
    bu = pPr.makeelement(qn("a:buChar"), {"char": "•"})
    pPr.append(bu)


def fill_text(tf, el):
    tf.word_wrap = True
    lines = el.get("text", "").split("\n")
    for i, line in enumerate(lines):
        par = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        par.alignment = ALIGN.get(el.get("align", "START"), PP_ALIGN.LEFT)
        if el.get("space_below"):
            par.space_after = Pt(el["space_below"])
        if el.get("bullets"):
            bullet(par)
        style_run(par.add_run(), el)
        par.runs[0].text = line


def add_table(slide, el):
    rows = el["rows"]
    nrows, ncols = len(rows), max(len(r) for r in rows)
    widths = el.get("col_widths") or [el["w"] / ncols] * ncols
    row_h = el.get("row_h", 0.45)
    gf = slide.shapes.add_table(nrows, ncols, Inches(el["x"]), Inches(el["y"]), Inches(sum(widths)), Inches(row_h * nrows))
    gf.name = el["id"]
    tbl = gf.table
    tbl.first_row = True
    tblPr = tbl._tbl.tblPr
    tblPr.set("bandRow", "0")
    style = tblPr.find(qn("a:tableStyleId"))
    if style is not None:
        style.text = "{5940675A-B579-460E-94D1-54222C63F5DA}"  # no style, table grid
    for c, w in enumerate(widths):
        tbl.columns[c].width = Inches(w)
    for r in range(nrows):
        tbl.rows[r].height = Inches(0.45 if r == 0 else row_h)
        for c in range(ncols):
            cell = tbl.cell(r, c)
            val = rows[r][c] if c < len(rows[r]) else ""
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_left = cell.margin_right = Inches(0.08)
            cell.margin_top = cell.margin_bottom = Inches(0.04)
            tf = cell.text_frame
            tf.word_wrap = True
            par = tf.paragraphs[0]
            align = (el.get("col_align") or ["START"] * ncols)[c]
            par.alignment = ALIGN.get(align, PP_ALIGN.LEFT)
            run = par.add_run()
            run.text = str(val)
            head = r == 0 and el.get("header")
            style_run(run, el, bold=bool(head), color=(el.get("header_color") if head and el.get("header_color") else INK))
            cell.fill.solid()
            cell.fill.fore_color.rgb = rgb(el["header_fill"]) if head and el.get("header_fill") else RGBColor(0xFF, 0xFF, 0xFF)


def build(spec, out):
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(10), Inches(5.625)
    blank = prs.slide_layouts[6]
    for s in spec["slides"]:
        slide = prs.slides.add_slide(blank)
        for el in s["elements"]:
            if el["type"] == "table":
                add_table(slide, el)
                continue
            box = (Inches(el["x"]), Inches(el["y"]), Inches(el["w"]), Inches(el["h"]))
            if el["type"] == "text":
                shp = slide.shapes.add_textbox(*box)
            else:
                shp = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE if el["type"] == "round_rect" else MSO_SHAPE.RECTANGLE, *box)
                shp.fill.solid()
                shp.fill.fore_color.rgb = rgb(el.get("fill", "#E5E7EB"))
                shp.line.fill.background()
                shp.shadow.inherit = False
                shp.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
            shp.name = el["id"]
            fill_text(shp.text_frame, el)
    prs.save(out)


if __name__ == "__main__":
    build(json.load(open(sys.argv[1], encoding="utf-8")), sys.argv[2])
    print(sys.argv[2])
