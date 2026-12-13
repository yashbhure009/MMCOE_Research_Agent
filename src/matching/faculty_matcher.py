import re
import unicodedata

TITLES = {"dr", "mr", "mrs", "ms", "prof", "miss"}
def tokens(value):
    text = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode()
    return [x.lower() for x in re.findall(r"[A-Za-z]+", text) if x.lower() not in TITLES]

def compare_author_name(faculty_name, author_name):
    """Conservative outcome: surname alone and ambiguous/weak forms cannot verify."""
    faculty, author = tokens(faculty_name), tokens(author_name)
    if len(faculty) < 2 or len(author) < 2: return "NO_MATCH"
    surname = faculty[-1]
    if surname not in author: return "NO_MATCH"
    given, observed = faculty[:-1], [x for x in author if x != surname]
    exact = sum(x in observed for x in given)
    initials = sum(any(y.startswith(x[0]) for y in observed) for x in given if x)
    if exact == len(given) and len(given) == len(observed): return "EXACT_MATCH"
    if exact: return "STRONG_MATCH"
    return "PARTIAL_MATCH" if initials else "NO_MATCH"
