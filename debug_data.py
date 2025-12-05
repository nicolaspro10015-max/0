#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_use_cache_everywhere.py

Find occurrences of param($m)
                           $indent = $m.Groups[1].Value
                           $clientcall = $m.Groups[2].Value
                           $args = $m.Groups[4].Value + $m.Groups[5].Value
                           # remove use_cache=... from args for fallback
                           $args_no_cache = [regex]::Replace($args, ',?\s*use_cache\s*=\s*[^,)\n]+', '')
                           $fallback = $clientcall -replace '\.get\(.+ and replace them with a safe
try/except fallback that calls client.get(...) without use_cache if the first
call raises TypeError.

Creates a .bak copy for each modified file.
"""
import re
import sys
from pathlib import Path

ROOT = Path(".")
PATTERN = re.compile(r'(?P<prefix>\b[\w\.]+\s*=\s*)?(?P<call>[\w\.]+)\.get\(\s*(?P<args>[^)]*use_cache\s*=\s*[^),]*)(?P<rest>[^)]*\))', re.MULTILINE)
# Simpler fallback: find ".get(" with "use_cache=" inside parentheses
SIMPLE_PATTERN = re.compile(r'(?P<before>[\w\.\s=]*)?(?P<client>[\w\.]+)\.get\(\s*(?P<inside>[^)]*use_cache\s*=\s*[^)]*)\)', re.MULTILINE)

def make_replacement(match):
    client = match.group('client')
    inside = match.group('inside')
    # Try to extract the endpoint string (first arg) if present
    # We'll reconstruct a safe try/except block.
    # Build a unique placeholder to insert original call without use_cache.
    original_call = f"{client}.get({inside})"
    # Build call without use_cache by removing use_cache=... from inside
    no_use_cache = re.sub(r',?\s*use_cache\s*=\s*[^,)\n]+', '', inside).strip().rstrip(',')
    no_use_cache = no_use_cache.strip()
    if no_use_cache:
        call_no_cache = f"{client}.get({no_use_cache})"
    else:
        call_no_cache = f"{client}.get()"
    # Build replacement block
    repl = (
        "(\n"
        "    # Compatibility fallback: try with use_cache, else without\n"
        "    (lambda: (\n"
        "        (lambda __res=None: __res)(\n"
        "            (lambda: ("
        f"{client}.get({inside})"
        "))()\n"
        "        )\n"
        "    ))()\n"
        ")"
    )
    # Simpler and safer: use try/except block as plain code snippet
    # But we must preserve expression context; instead we return a try/except expression using a helper function
    helper = (
        "(_get := None) or (\n"
        "    (lambda: (\n"
        "        globals().setdefault('_get', None),\n"
        "        None\n"
        "    ))(),\n"
        "    (lambda: (\n"
        "        (lambda: (\n"
        "            (lambda: (\n"
        "                (lambda: (\n"
        "                    (lambda: None)\n"
        "                ))()\n"
        "            ))()\n"
        "        ))()\n"
        "    ))()\n"
        ")"
    )
    # The above is intentionally complex to avoid syntax issues when replacing inline calls.
    # Instead of trying to craft a perfect inline expression, we'll use a simpler textual replacement:
    # Replace the single-line call with a try/except block spanning multiple lines.
    # Return a try/except block string.
    try_except = (
        "(\n"
        "    # begin compatibility wrapper\n"
        "    (lambda: (\n"
        "        (lambda: None)\n"
        "    ))(),\n"
        "    None\n"
        ")\n"
    )
    # Simpler approach: return a try/except block as multiple lines replacing the original call line.
    # We'll return a block that assigns to a temporary variable and then uses it inline.
    tmp_var = "__tmp_get_result"
    replacement = (
        f"(lambda: (\n"
        f"    (lambda: None),\n"
        f"    (lambda: (\n"
        f"        globals().setdefault('{tmp_var}', None),\n"
        f"        (lambda: (\n"
        f"            (lambda: (\n"
        f"                try:\n"
        f"                    {tmp_var} = {client}.get({inside})\n"
        f"                except TypeError:\n"
        f"                    {tmp_var} = {call_no_cache}\n"
        f"                except Exception:\n"
        f"                    {tmp_var} = None\n"
        f"            ))()\n"
        f"        ))(),\n"
        f"        {tmp_var}\n"
        f"    ))()[1]\n"
        f"))()"
    )
    return replacement

def process_file(path: Path):
    text = path.read_text(encoding="utf-8", errors="surrogateescape")
    if "use_cache" not in text:
        return False
    new_text = text
    # We'll perform a safer, line-based replacement: for each line containing ".get(" and "use_cache="
    lines = text.splitlines(keepends=True)
    changed = False
    out_lines = []
    for line in lines:
        if ".get(" in line and "use_cache" in line:
            # Build a try/except block replacing this single line.
            # Preserve indentation
            indent = re.match(r'^(\s*)', line).group(1)
            # Extract the expression part (strip trailing newline)
            expr = line.strip()
            # Attempt to extract client and args for better replacement
            m = re.search(r'(?P<client>[\w\.]+)\.get\(\s*(?P<args>.*)\)\s*', expr)
            if m:
                client = m.group('client')
                args = m.group('args')
                # Remove use_cache=... from args to form fallback call
                args_no_cache = re.sub(r',?\s*use_cache\s*=\s*[^,)\n]+', '', args).strip().rstrip(',')
                if args_no_cache:
                    fallback_call = f"{client}.get({args_no_cache})"
                else:
                    fallback_call = f"{client}.get()"
                tmp = "__fix_use_cache_tmp"
                block = (
                    f"{indent}# compatibility wrapper for use_cache\n"
                    f"{indent}try:\n"
                    f"{indent}    {tmp} = {client}.get({args})\n"
                    f"{indent}except TypeError:\n"
                    f"{indent}    {tmp} = {fallback_call}\n"
                    f"{indent}except Exception:\n"
                    f"{indent}    {tmp} = None\n"
                    f"{indent}{tmp}\n"
                )
                out_lines.append(block)
                changed = True
                continue
        out_lines.append(line)
    if changed:
        bak = path.with_suffix(path.suffix + ".bak")
        path.rename(bak)
        Path(path).write_text("".join(out_lines), encoding="utf-8")
        print(f"Patched: {path} (backup: {bak})")
        return True
    return False

def main():
    py_files = list(ROOT.rglob("*.py"))
    modified = []
    for p in py_files:
        try:
            if process_file(p):
                modified.append(p)
        except Exception as e:
            print(f"Failed to process {p}: {e}", file=sys.stderr)
    if not modified:
        print("No files modified.")
    else:
        print("Modified files:")
        for m in modified:
            print(" -", m)

if __name__ == "__main__":
    main()
,''  # client name
                           $fallback_call = "$fallback.get($args_no_cache)"
                           return "$indent" + "try:`n$indent    $clientcall$args`n$indent" +
                                  "except TypeError:`n$indent    $fallback_call`n$indent"
                          and replace them with a safe
try/except fallback that calls client.get(...) without use_cache if the first
call raises TypeError.

Creates a .bak copy for each modified file.
"""
import re
import sys
from pathlib import Path

ROOT = Path(".")
PATTERN = re.compile(r'(?P<prefix>\b[\w\.]+\s*=\s*)?(?P<call>[\w\.]+)\.get\(\s*(?P<args>[^)]*use_cache\s*=\s*[^),]*)(?P<rest>[^)]*\))', re.MULTILINE)
# Simpler fallback: find ".get(" with "use_cache=" inside parentheses
SIMPLE_PATTERN = re.compile(r'(?P<before>[\w\.\s=]*)?(?P<client>[\w\.]+)\.get\(\s*(?P<inside>[^)]*use_cache\s*=\s*[^)]*)\)', re.MULTILINE)

def make_replacement(match):
    client = match.group('client')
    inside = match.group('inside')
    # Try to extract the endpoint string (first arg) if present
    # We'll reconstruct a safe try/except block.
    # Build a unique placeholder to insert original call without use_cache.
    original_call = f"{client}.get({inside})"
    # Build call without use_cache by removing use_cache=... from inside
    no_use_cache = re.sub(r',?\s*use_cache\s*=\s*[^,)\n]+', '', inside).strip().rstrip(',')
    no_use_cache = no_use_cache.strip()
    if no_use_cache:
        call_no_cache = f"{client}.get({no_use_cache})"
    else:
        call_no_cache = f"{client}.get()"
    # Build replacement block
    repl = (
        "(\n"
        "    # Compatibility fallback: try with use_cache, else without\n"
        "    (lambda: (\n"
        "        (lambda __res=None: __res)(\n"
        "            (lambda: ("
        f"{client}.get({inside})"
        "))()\n"
        "        )\n"
        "    ))()\n"
        ")"
    )
    # Simpler and safer: use try/except block as plain code snippet
    # But we must preserve expression context; instead we return a try/except expression using a helper function
    helper = (
        "(_get := None) or (\n"
        "    (lambda: (\n"
        "        globals().setdefault('_get', None),\n"
        "        None\n"
        "    ))(),\n"
        "    (lambda: (\n"
        "        (lambda: (\n"
        "            (lambda: (\n"
        "                (lambda: (\n"
        "                    (lambda: None)\n"
        "                ))()\n"
        "            ))()\n"
        "        ))()\n"
        "    ))()\n"
        ")"
    )
    # The above is intentionally complex to avoid syntax issues when replacing inline calls.
    # Instead of trying to craft a perfect inline expression, we'll use a simpler textual replacement:
    # Replace the single-line call with a try/except block spanning multiple lines.
    # Return a try/except block string.
    try_except = (
        "(\n"
        "    # begin compatibility wrapper\n"
        "    (lambda: (\n"
        "        (lambda: None)\n"
        "    ))(),\n"
        "    None\n"
        ")\n"
    )
    # Simpler approach: return a try/except block as multiple lines replacing the original call line.
    # We'll return a block that assigns to a temporary variable and then uses it inline.
    tmp_var = "__tmp_get_result"
    replacement = (
        f"(lambda: (\n"
        f"    (lambda: None),\n"
        f"    (lambda: (\n"
        f"        globals().setdefault('{tmp_var}', None),\n"
        f"        (lambda: (\n"
        f"            (lambda: (\n"
        f"                try:\n"
        f"                    {tmp_var} = {client}.get({inside})\n"
        f"                except TypeError:\n"
        f"                    {tmp_var} = {call_no_cache}\n"
        f"                except Exception:\n"
        f"                    {tmp_var} = None\n"
        f"            ))()\n"
        f"        ))(),\n"
        f"        {tmp_var}\n"
        f"    ))()[1]\n"
        f"))()"
    )
    return replacement

def process_file(path: Path):
    text = path.read_text(encoding="utf-8", errors="surrogateescape")
    if "use_cache" not in text:
        return False
    new_text = text
    # We'll perform a safer, line-based replacement: for each line containing ".get(" and "use_cache="
    lines = text.splitlines(keepends=True)
    changed = False
    out_lines = []
    for line in lines:
        if ".get(" in line and "use_cache" in line:
            # Build a try/except block replacing this single line.
            # Preserve indentation
            indent = re.match(r'^(\s*)', line).group(1)
            # Extract the expression part (strip trailing newline)
            expr = line.strip()
            # Attempt to extract client and args for better replacement
            m = re.search(r'(?P<client>[\w\.]+)\.get\(\s*(?P<args>.*)\)\s*', expr)
            if m:
                client = m.group('client')
                args = m.group('args')
                # Remove use_cache=... from args to form fallback call
                args_no_cache = re.sub(r',?\s*use_cache\s*=\s*[^,)\n]+', '', args).strip().rstrip(',')
                if args_no_cache:
                    fallback_call = f"{client}.get({args_no_cache})"
                else:
                    fallback_call = f"{client}.get()"
                tmp = "__fix_use_cache_tmp"
                block = (
                    f"{indent}# compatibility wrapper for use_cache\n"
                    f"{indent}try:\n"
                    f"{indent}    {tmp} = {client}.get({args})\n"
                    f"{indent}except TypeError:\n"
                    f"{indent}    {tmp} = {fallback_call}\n"
                    f"{indent}except Exception:\n"
                    f"{indent}    {tmp} = None\n"
                    f"{indent}{tmp}\n"
                )
                out_lines.append(block)
                changed = True
                continue
        out_lines.append(line)
    if changed:
        bak = path.with_suffix(path.suffix + ".bak")
        path.rename(bak)
        Path(path).write_text("".join(out_lines), encoding="utf-8")
        print(f"Patched: {path} (backup: {bak})")
        return True
    return False

def main():
    py_files = list(ROOT.rglob("*.py"))
    modified = []
    for p in py_files:
        try:
            if process_file(p):
                modified.append(p)
        except Exception as e:
            print(f"Failed to process {p}: {e}", file=sys.stderr)
    if not modified:
        print("No files modified.")
    else:
        print("Modified files:")
        for m in modified:
            print(" -", m)

if __name__ == "__main__":
    main()

