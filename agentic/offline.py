"""SIMULATED backend for offline runs and tests. Texts are short paraphrases written for this
project; the figures are approximate and for demonstration only. Every result is flagged
simulated=True and the report says so."""
from typing import Any, Dict

# (summary_text, full_text). Germany's summary deliberately omits the figure so that the
# 'summary too thin -> fetch full article' recovery path is exercised naturally.
_ARTICLES = {
    "japan": ("Japan",
              "Japan is an island country in East Asia. It has a population of about 124 million, "
              "making it one of the most populous countries in the world.", None),
    "germany": ("Germany",
                "Germany is a country in Central Europe and a federal parliamentary republic.",
                "Germany is a country in Central Europe. Germany has a population of over 84 million "
                "people, making it the most populous member state of the European Union."),
    "india": ("India", "India is a country in South Asia. It has a population of about 1.43 billion.", None),
    "canada": ("Canada", "Canada is a country in North America with a population of about 40 million.", None),
    "france": ("France", "France is a country in Western Europe with a population of about 68 million.", None),
    "brazil": ("Brazil", "Brazil is a country in South America with a population of about 203 million.", None),
}


class SimulatedBackend:
    simulated = True

    def lookup(self, query: str, depth: str) -> Dict[str, Any]:
        key = query.lower().replace("statistics", "").replace("population", "").strip()
        for name, (title, summary, full) in _ARTICLES.items():
            if name in key:
                text = (full or summary) if depth == "full" else summary
                return {"title": title, "url": f"simulated://wikipedia/{title}", "text": text}
        return {"title": None, "url": None, "text": ""}
