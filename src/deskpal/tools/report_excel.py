"""Native Excel charts use only fixed internal cell references. Untrusted strings stay literal."""
from io import BytesIO
import math

import xlsxwriter

from .report import number, units

_PALETTE = ("#594FD8", "#008579", "#CA6126", "#AC4584")


def _chart(book, sheet, plot, columns, header, pos):
    shape = {"line": "line", "bar": "column", "scatter": "scatter"}[plot.kind]
    chart = book.add_chart({"type": shape})
    x = columns.index(plot.x_name)
    end = header + len(plot.labels)
    sheet_id = sheet.get_name()
    for i, key in enumerate(plot.series):
        col = columns.index(key)
        color = _PALETTE[i]
        spec = {"name": [sheet_id, header, col], "categories": [sheet_id, header+1, x, end, x],
                "values": [sheet_id, header+1, col, end, col]}
        if shape == "column":
            spec.update(fill={"color": color}, border={"none": True})
        else:
            spec["line"] = {"color": color, "width": 2.25} if shape == "line" else {"none": True}
            if shape == "scatter" or len(plot.labels) < 40:
                spec["marker"] = {"type": "circle", "size": 5, "fill": {"color": color},
                                  "border": {"color": color}}
        chart.add_series(spec)
    # XlsxWriter interprets names resembling Sheet!A1 as formulas. Use a literal
    # heading above the chart and only host-generated references for its labels.
    chart.set_title({"none": True})
    chart.set_x_axis({"name": [sheet_id, header, x], "num_font": {"size": 10}})
    chart.set_y_axis({"major_gridlines": {"visible": True, "line": {"color": "#E1E6EF"}}})
    chart.set_legend({"position": "bottom"})
    chart.set_size({"width": 630, "height": 308})
    sheet.insert_chart(pos, 0, chart)


def render(title, sections, check):
    target = BytesIO()
    options = {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False,
               "strings_to_numbers": False}
    with xlsxwriter.Workbook(target, options) as book:
        book.set_properties({"title": title, "author": "Deskpal"})

        def style(**values):
            return book.add_format({"font_name": "Microsoft YaHei", "font_size": 11,
                                    "font_color": "#192940", "valign": "vcenter",
                                    "text_wrap": True, **values})

        main = style(bold=True, font_size=18)
        heading = style(font_size=14, bold=True, font_color="#354B80")
        body = style()
        header_style = style(bold=True, bg_color="#24395B", font_color="#FFFFFF")
        cells = {(i, numeric): style(bg_color=("#FFFFFF", "#F3F6FA")[i],
                                     align="right" if numeric else "left")
                 for i in range(2) for numeric in (True, False)}
        for index, section in enumerate(sections, 1):
            check()
            sheet = book.add_worksheet(f"报告{index}")
            sheet.hide_gridlines(2)
            sheet.set_tab_color(_PALETTE[(index-1) % len(_PALETTE)])
            sheet.fit_to_pages(1, 0)
            sheet.set_margins(.5, .5, .65, .65)
            sheet.set_footer("&C&P / &N")
            table = section.table
            fields = list(table.columns) if table else []
            widths = [max(16, min(44, max(units(k)+4, max(map(units, table.columns[k]))+3))) for k in fields]
            widths += [17]*max(0, 6-len(widths))
            if len(widths) > 6:
                sheet.set_landscape()
            for col, width in enumerate(widths):
                sheet.set_column(col, col, width)
            row = 0

            def paragraph(value, fmt, height, wrap):
                nonlocal row
                # Keep merged rows within Excel's maximum height even for long CJK text.
                while value:
                    part, value = value[:wrap*4], value[wrap*4:]
                    sheet.merge_range(row, 0, row, 5, "", fmt)
                    sheet.write_string(row, 0, part, fmt)
                    sheet.set_row(row, 8+height*max(1, math.ceil(units(part)/wrap)))
                    row += 1

            paragraph(title, main, 29, 46)
            if section.heading:
                paragraph(section.heading, heading, 23, 60)
            for line in section.text.expandtabs(4).splitlines():
                paragraph(line, body, 19, 76)
            if not table:
                continue
            if section.chart:
                plot = section.chart
                paragraph(plot.title + (f" · {plot.y_label}" if plot.y_label else ""), heading, 23, 60)
                pos = row
                for _ in range(16):
                    sheet.set_row(row, 15)
                    row += 1
            header = row
            for col, name in enumerate(fields):
                sheet.write_string(row, col, name, header_style)
            sheet.set_row(row, 10+19*max(math.ceil(units(k)/(widths[i]-5)) for i,k in enumerate(fields)))
            for i, values in enumerate(section.rows()):
                if i % 128 == 0:
                    check()
                row += 1
                lines = 1
                for col, (name, value) in enumerate(zip(fields, values)):
                    numeric = name in section.numeric and bool(value)
                    fmt = cells[i % 2, numeric]
                    if numeric:
                        sheet.write_number(row, col, number(value), fmt)
                    elif value:
                        sheet.write_string(row, col, value, fmt)
                        lines = max(lines, math.ceil(units(value)/(widths[col]-3)))
                    else:
                        sheet.write_blank(row, col, None, fmt)
                sheet.set_row(row, min(405, 6+18*lines))
            sheet.autofilter(header, 0, row, len(fields)-1)
            if header < 9:
                sheet.freeze_panes(header+1, 0)
            sheet.repeat_rows(header)
            if section.chart:
                _chart(book, sheet, section.chart, fields, header, pos)
    return target.getvalue()
