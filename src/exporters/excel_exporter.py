from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
def write_workbook(path, sheets):
    book = Workbook(); book.remove(book.active)
    for title, columns, rows in sheets:
        sheet = book.create_sheet(title); sheet.append(columns)
        for row in rows: sheet.append([row.get(column, "NA") for column in columns])
        sheet.freeze_panes = "A2"; sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font=Font(bold=True,color="FFFFFF"); cell.fill=PatternFill("solid",fgColor="1F4E78"); cell.alignment=Alignment(wrap_text=True)
        for col in sheet.columns:
            sheet.column_dimensions[get_column_letter(col[0].column)].width=min(55,max(13,max(len(str(c.value or "")) for c in col[:100])+2))
    book.save(path)
