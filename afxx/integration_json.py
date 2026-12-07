"""Edit JSON/JSONC object fields without reformatting unrelated settings."""
import json
import re

# Mask comments and trailing commas, retaining offsets into the original text.
_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|//[^\r\n]*|/\*[\s\S]*?\*/')


def parse(text):
    masked = _TOKEN.sub(lambda m: m[0] if m[0].startswith('"') else
                        ''.join('\n' if c == '\n' else ' ' for c in m[0]), text)
    masked = re.sub(r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])',
                    lambda m: ' ' if m[0] == ',' else m[0], masked)

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result

    def reject_constant(_):
        raise ValueError('invalid JSON number')

    document = json.loads(masked, object_pairs_hook=unique, parse_constant=reject_constant)
    if not isinstance(document, dict):
        raise TypeError('expected JSON object')
    return document, masked


def set_field(text, path, value):
    """Set one object path; parse before editing so malformed files are untouched."""
    _, masked = parse(text)
    decoder = json.JSONDecoder()

    def skip(index):
        while masked[index].isspace():
            index += 1
        return index

    def edit(start, keys):
        index = skip(start)
        if masked[index] != '{':
            raise ValueError('expected JSON object along configuration path')
        index = skip(index + 1)
        last_end = None
        while masked[index] != '}':
            key, key_end = decoder.raw_decode(masked, index)
            value_start = skip(skip(key_end) + 1)  # colon
            _, end = decoder.raw_decode(masked, value_start)
            if key == keys[0]:
                if len(keys) > 1:
                    return edit(value_start, keys[1:])
                return text[:value_start] + json.dumps(value, ensure_ascii=False) + text[end:]
            last_end = end
            index = skip(end)
            if masked[index] == ',':
                index = skip(index + 1)
        nested = value
        for key in reversed(keys[1:]):
            nested = {key: nested}
        addition = json.dumps(keys[0]) + ': ' + json.dumps(nested, ensure_ascii=False)
        # Insert after the last value, before its comments/trailing comma.
        if last_end is not None:
            return text[:last_end] + ',\n' + addition + text[last_end:]
        return text[:index] + addition + text[index:]

    updated = edit(0, path)
    parse(updated)
    return updated
