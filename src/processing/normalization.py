import re
import unicodedata

def clean(value):
    if value is None: return "NA"
    value = str(value).strip()
    return "NA" if not value or value.lower() in {"nan", "none", "null"} else value

def normalized(value):
    text = unicodedata.normalize("NFKD", str(value or ""))
    return re.sub(r"[^a-z0-9]", "", text.encode("ascii", "ignore").decode().lower())
