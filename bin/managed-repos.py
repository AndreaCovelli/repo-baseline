#!/usr/bin/env python3
"""Select repositories using Renovate's root-first config precedence."""
import json
import sys


def strip_comments(text):
    out = []
    i = 0
    quoted = False
    while i < len(text):
        c = text[i]
        if quoted:
            out.append(c)
            if c == '\\' and i + 1 < len(text):
                i += 1
                out.append(text[i])
            elif c == '"':
                quoted = False
        elif c == '"':
            quoted = True
            out.append(c)
        elif text[i:i + 2] == '//':
            i += 2
            while i < len(text) and text[i] not in '\r\n':
                i += 1
            continue
        elif text[i:i + 2] == '/*':
            end = text.find('*/', i + 2)
            if end < 0:
                raise ValueError('unterminated block comment')
            out.append(' ')
            i = end + 2
            continue
        else:
            out.append(c)
        i += 1
    return ''.join(out)


preset, owner = sys.argv[1:]
for line in sys.stdin:
    node = json.loads(line)
    if node.get('a') is not None:
        blob, path = node['a'], 'renovate.json'
    else:
        blob, path = node.get('b'), '.github/renovate.json'
    if blob is None:
        continue
    try:
        config = json.loads(strip_comments(blob['text']))
        extends = config.get('extends', [])
        if not isinstance(extends, list) or not all(
            isinstance(item, str) for item in extends
        ):
            raise ValueError('extends must be an array of strings')
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        print(f'{owner}/{node["name"]}: {path}: {error}', file=sys.stderr)
        sys.exit(2)
    if any(
        item == preset or item.startswith((preset + '#', preset + ':'))
        for item in extends
    ):
        print(node['name'])
