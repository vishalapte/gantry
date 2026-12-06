"""What every API client here shares, and nothing that names an API: the refusal that means
exit 2, the credentials files, and the one HTTP function. Its one home: every API client calls
`api_client.http`, so the tests replace one function for every API.
"""

import json
import stat
import urllib.error
import urllib.request


class Refusal(Exception):
    """The run cannot decide; exit 2 with this message."""


class Unreachable(Refusal):
    """No answer came back (a timeout or a network error), so a write may be resent."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Follow no redirect: urllib's default handler would resend the request, credential
    headers and all, to wherever the Location names. The 3xx comes back as an HTTPError."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def load_credentials(files):
    """Every key in `files` ({path: names}), read from its file; refuse a missing key or an open file.

    A file holds KEY=VALUE lines and must be mode 600: readable by its owner alone.
    """
    found = {}
    for path, names in files.items():
        values = {}
        if path.exists():
            if path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
                raise Refusal(f"{path} is readable by others; run: chmod 600 {path}")
            for line in path.read_text().splitlines():
                key, sep, value = line.strip().partition("=")
                if sep:
                    values[key.strip()] = value.strip().strip("'\"")
        missing = [name for name in names if not values.get(name)]
        if missing:
            raise Refusal(f"{path} must set {', '.join(missing)}")
        found.update({name: values[name] for name in names})
    return found


def http(method, url, headers, body=None):
    """Return (status, parsed body). The body is JSON when it parses, else text. A Retry-After
    header is copied into a JSON object body as `_retry_after`, a key no API here answers with.
    A redirect is refused, never followed, so the credentials in `headers` go to `url` alone."""
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with OPENER.open(request, timeout=60) as response:
            status, raw, retry_after = response.status, response.read(), response.headers.get("Retry-After")
    except urllib.error.HTTPError as err:
        if 300 <= err.code < 400:
            raise Refusal(f"{method} {url} -> {err.code}, a redirect to {err.headers.get('Location')}: "
                          "refused, never followed") from err
        status, raw, retry_after = err.code, err.read(), err.headers.get("Retry-After")
    except OSError as err:  # URLError, and a timeout while reading
        raise Unreachable(f"{method} {url}: {getattr(err, 'reason', err)}") from err
    text = raw.decode(errors="replace")
    try:
        parsed = json.loads(text)
    except ValueError:
        return status, text
    if isinstance(parsed, dict) and retry_after:
        parsed["_retry_after"] = retry_after
    return status, parsed


def message_of(body):
    """An API's error body as one line of text."""
    if isinstance(body, dict):
        body = body.get("message") or body.get("error") or json.dumps(body)
    if isinstance(body, list):
        return "; ".join(message_of(item) for item in body)
    return str(body).strip()
