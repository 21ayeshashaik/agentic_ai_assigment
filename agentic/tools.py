"""Tools the agent can call. Each returns a dict and raises TransientToolError / PermanentToolError."""
from __future__ import annotations

import ast
import json
import math
import operator
import os
import re
import socket
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

from .errors import PermanentToolError, TransientToolError


@dataclass
class Tool:
    name: str
    description: str
    fn: Callable[..., Dict[str, Any]]
    required_keys: tuple = ()          # keys every successful result must contain


# --------------------------------------------------------------------------- calculator
_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod,
        ast.FloorDiv: operator.floordiv}
_UN = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCS = {"abs": abs, "round": round, "min": min, "max": max, "sqrt": math.sqrt}


def _eval(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) \
            and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
        l, r = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(r) > 64:
            raise PermanentToolError("exponent too large")
        return _BIN[type(node.op)](l, r)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UN:
        return _UN[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
            and node.func.id in _FUNCS and not node.keywords:
        return _FUNCS[node.func.id](*[_eval(a) for a in node.args])
    raise PermanentToolError(f"unsupported syntax in expression: {type(node).__name__}")


def calculator(expression: str) -> Dict[str, Any]:
    """Safely evaluate an arithmetic expression (AST whitelist, no names/attributes)."""
    if not isinstance(expression, str) or not expression.strip():
        raise PermanentToolError("expression must be a non-empty string")
    try:
        value = _eval(ast.parse(expression.strip(), mode="eval"))
    except SyntaxError as e:
        raise PermanentToolError(f"invalid expression: {e.msg}") from e
    except ZeroDivisionError as e:
        raise PermanentToolError("division by zero") from e
    return {"expression": expression, "value": float(value)}


# --------------------------------------------------------------------------- python executor
def python_exec(code: str, timeout: float = 5.0) -> Dict[str, Any]:
    """Run code in an isolated interpreter (-I) in a temp dir with a timeout. Not a security
    sandbox against hostile code (see README limitations); it bounds time and filesystem cwd."""
    if not isinstance(code, str) or not code.strip():
        raise PermanentToolError("code must be a non-empty string")
    with tempfile.TemporaryDirectory() as tmp:
        try:
            p = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True,
                               timeout=timeout, cwd=tmp, env={"PATH": os.environ.get("PATH", "")})
        except subprocess.TimeoutExpired as e:
            raise TransientToolError(f"python_exec timed out after {timeout}s") from e
    if p.returncode != 0:
        raise PermanentToolError(f"python exited {p.returncode}: {p.stderr.strip()[-300:]}")
    out = p.stdout.strip()
    result: Dict[str, Any] = {"stdout": out[:4000]}
    try:
        result["value"] = float(out)
    except ValueError:
        pass
    return result


# --------------------------------------------------------------------------- file reader
def make_file_reader(root: str) -> Callable[..., Dict[str, Any]]:
    root_abs = os.path.realpath(root)

    def file_read(path: str, max_chars: int = 20000) -> Dict[str, Any]:
        full = os.path.realpath(os.path.join(root_abs, path))
        if os.path.commonpath([root_abs, full]) != root_abs:
            raise PermanentToolError("path escapes the allowed workspace")
        if not os.path.isfile(full):
            raise PermanentToolError(f"file not found: {path}")
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            text = f.read(max_chars + 1)
        return {"path": path, "text": text[:max_chars], "truncated": len(text) > max_chars}
    return file_read


# --------------------------------------------------------------------------- figure extraction
SCALES = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12}
_NUM = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(thousand|million|billion|trillion)?", re.I)


_OLD_YEAR = re.compile(r"\b1[5-9]\d\d\b")      # years 1500-1999 => sentence is probably historical


def find_figures(text: str, keyword: str):
    """All candidate figures: first number after `keyword` in each sentence containing it.
    Bare integers that look like years (1500-2100, no comma/scale) are skipped. Each candidate gets a
    score: +2 if the sentence mentions no pre-2000 year (likely current), +1 if the number sits right
    after the keyword (likely the statistic itself rather than an aside)."""
    kw, out = keyword.lower(), []
    for sent in re.split(r"(?<=[.!?])\s+", text or ""):
        low = sent.lower()
        if kw not in low:
            continue
        start = low.index(kw) + len(kw)
        for m in _NUM.finditer(sent[start:]):
            digits, scale = m.group(1), (m.group(2) or "").lower()
            if not scale and "," not in digits and "." not in digits and 1500 <= int(digits) <= 2100:
                continue
            score = (0 if _OLD_YEAR.search(sent) else 2) + (1 if m.start() <= 40 else 0)
            out.append({"value": float(digits.replace(",", "")) * SCALES.get(scale, 1),
                        "raw": m.group(0).strip(), "sentence": sent.strip(), "score": score})
            break
    return out


def find_figure(text: str, keyword: str) -> Optional[Dict[str, Any]]:
    """Best candidate (highest score, earliest on ties) or None."""
    cands = find_figures(text, keyword)
    return max(cands, key=lambda c: c["score"]) if cands else None   # max() keeps the first of equals


def extract_figure(text: str, keyword: str) -> Dict[str, Any]:
    cands = find_figures(text, keyword)
    if not cands:
        raise PermanentToolError(f"no figure found for '{keyword}'")
    best = max(cands, key=lambda c: c["score"])
    return {**best, "alternatives": [{"raw": c["raw"], "sentence": c["sentence"][:160]} for c in cands if c is not best]}


# --------------------------------------------------------------------------- web search backends
UA = "AgenticInternAssignment/1.0 (educational take-home)"


def _http_json(url: str, timeout: float = 10.0) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        cls = TransientToolError if e.code == 429 or e.code >= 500 else PermanentToolError
        raise cls(f"HTTP {e.code} from {urllib.parse.urlsplit(url).netloc}") from e
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
        raise TransientToolError(f"network error: {e}") from e
    except json.JSONDecodeError as e:
        raise TransientToolError("response was not valid JSON") from e


class WikipediaBackend:
    """Live backend: Wikipedia search + summary/full-article text (public, keyless API)."""
    api = "https://en.wikipedia.org/w/api.php"
    simulated = False

    def lookup(self, query: str, depth: str) -> Dict[str, Any]:
        q = urllib.parse.urlencode({"action": "query", "list": "search", "srsearch": query,
                                    "srlimit": 1, "format": "json"})
        hits = _http_json(f"{self.api}?{q}").get("query", {}).get("search", [])
        if not hits:
            return {"title": None, "url": None, "text": ""}
        title = hits[0]["title"]
        params = {"action": "query", "prop": "extracts", "explaintext": 1, "titles": title,
                  "format": "json", "redirects": 1}
        if depth != "full":
            params["exintro"] = 1
        pages = _http_json(f"{self.api}?{urllib.parse.urlencode(params)}")["query"]["pages"]
        text = next(iter(pages.values())).get("extract", "")
        url = "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_"))
        return {"title": title, "url": url, "text": text[:80000]}


def make_web_search(backend) -> Callable[..., Dict[str, Any]]:
    def web_search(query: str, depth: str = "summary") -> Dict[str, Any]:
        if not isinstance(query, str) or not query.strip():
            raise PermanentToolError("query must be a non-empty string")
        if depth not in ("summary", "full"):
            raise PermanentToolError("depth must be 'summary' or 'full'")
        r = backend.lookup(query.strip(), depth)
        r.update(query=query.strip(), depth=depth, simulated=getattr(backend, "simulated", False))
        return r
    return web_search


def build_tools(backend, workspace: str = ".") -> Dict[str, Tool]:
    t = [
        Tool("web_search", "Look up a topic on Wikipedia; depth=summary|full", make_web_search(backend),
             ("text", "title")),
        Tool("extract_figure", "Pull the first number after a keyword from text", extract_figure,
             ("value", "sentence")),
        Tool("calculator", "Evaluate an arithmetic expression", calculator, ("value",)),
        Tool("python_exec", "Run a short Python snippet (timeout, isolated)", python_exec, ("stdout",)),
        Tool("file_read", "Read a text file inside the workspace", make_file_reader(workspace), ("text",)),
    ]
    return {x.name: x for x in t}
