import os
import ssl
import sys
import urllib.error
import urllib.request
from argparse import ArgumentParser
from logging import warning

from twisted.internet.defer import DeferredList
from twisted.internet.threads import deferToThread


class FetchError(Exception):
    pass


class HTTPCodeError(FetchError):
    def __init__(self, http_code, body):
        self.http_code = http_code
        self.body = body

    def __str__(self):
        return f"Server returned HTTP code {self.http_code:d}"

    def __repr__(self):
        return f"<HTTPCodeError http_code={self.http_code:d}>"


class PyCurlError(FetchError):
    def __init__(self, error_code, message):
        self.error_code = error_code
        self._message = message

    def __str__(self):
        return f"Error {self.error_code:d}: {self.message}"

    def __repr__(self):
        return f"<PyCurlError args=({self.error_code:d}, '{self.message}')>"

    @property
    def message(self):
        return self._message


def fetch(
    url,
    post=False,
    data="",
    headers={},
    cainfo=None,
    curl=None,
    connect_timeout=30,
    total_timeout=600,
    insecure=False,
    follow=True,
    user_agent=None,
    proxy=None,
):
    """Retrieve a URL and return the content.

    @param url: The url to be fetched.
    @param post: If true, the POST method will be used (defaults to GET).
    @param data: Data to be sent to the server as the POST content.
    @param headers: Dictionary of header => value entries to be used on the
        request.
    @param curl: Deprecated. Previously a pycurl.Curl instance to reuse.
        Ignored in the current implementation; pass None or omit it.
    @param cainfo: Path to the file with CA certificates.
    @param insecure: If true, perform curl using insecure option which will
        not attempt to verify authenticity of the peer's certificate. (Used
        during autodiscovery)
    @param follow: If True, follow HTTP redirects (default True).
    @param user_agent: The user-agent to set in the request.
    @param proxy: The proxy url to use for the request.
    """

    if not isinstance(data, bytes):
        data = data.encode("utf-8")

    if insecure:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    else:
        if cainfo and url.startswith("https:"):
            if not os.access(cainfo, os.R_OK):
                warning(
                    "SSL certificate provided is not accessible by landscape "
                    + "client. Please place in directory that is readable such "
                    + "as '/etc/ssl/certs'",
                )
        ctx = ssl.create_default_context(cafile=cainfo)
        # verify_depth=100: GnuTLS hard-limits chains to 16 with no override
        # via libcurl/pycurl; 
        # OpenSSL defaults to 100 and exposes configurable option here.
        ctx.verify_depth = 100

    req_headers = {k: v for k, v in sorted(headers.items())}
    if user_agent is not None:
        req_headers["User-Agent"] = user_agent

    req = urllib.request.Request(
        url,
        data=data if (post and data) else None,
        headers=req_headers,
        method="POST" if post else "GET",
    )

    handlers = [urllib.request.HTTPSHandler(context=ctx)]
    if not follow:
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, hdrs, newurl):
                return None
        handlers.append(_NoRedirect())
    if proxy is not None:
        handlers.append(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        )

    try:
        response = urllib.request.build_opener(*handlers).open(
            req, timeout=connect_timeout
        )
        body = response.read()
        http_code = response.status
    except urllib.error.HTTPError as e:
        raise HTTPCodeError(e.code, e.read())
    except (ssl.SSLError, OSError) as e:
        raise PyCurlError(0, str(e))

    if http_code != 200:
        raise HTTPCodeError(http_code, body)

    return body


def fetch_async(*args, **kwargs):
    """Retrieve a URL asynchronously.

    @return: A C{Deferred} resulting in the URL content.
    """
    return deferToThread(fetch, *args, **kwargs)


def fetch_many_async(urls, callback=None, errback=None, **kwargs):
    """
    Retrieve a list of URLs asynchronously.

    @param callback: Optionally, a function that will be fired one time for
        each successful URL, and will be passed its content and the URL itself.
    @param errback: Optionally, a function that will be fired one time for each
        failing URL, and will be passed the failure and the URL itself.
    @return: A C{DeferredList} whose callback chain will be fired as soon as
        all downloads have terminated. If an error occurs, the errback chain
        of the C{DeferredList} will be fired immediatly.
    """
    results = []
    for url in urls:
        result = fetch_async(url, **kwargs)
        if callback:
            result.addCallback(callback, url)
        if errback:
            result.addErrback(errback, url)
        results.append(result)
    return DeferredList(results, fireOnOneErrback=True, consumeErrors=True)


def url_to_filename(url, directory=None):
    """Return the last component of the given C{url}.

    @param url: The URL to get the filename from.
    @param directory: Optionally a path to prepend to the returned filename.

    @note: Any trailing slash in the C{url} will be removed
    """
    filename = url.rstrip("/").split("/")[-1]
    if directory is not None:
        filename = os.path.join(directory, filename)
    return filename


def fetch_to_files(urls, directory, logger=None, **kwargs):
    """
    Retrieve a list of URLs and save their content as files in a directory.

    @param urls: The list URLs to fetch.
    @param directory: The directory to save the files to, the name of the file
        will equal the last fragment of the URL.
    @param logger: Optional function to be used to log errors for failed URLs.
    """

    def write(data, url):
        filename = url_to_filename(url, directory=directory)
        fd = open(filename, "wb")
        fd.write(data)
        fd.close()

    def log_error(failure, url):
        if logger:
            logger(
                f"Couldn't fetch file from {url} ({str(failure.value)})",
            )
        return failure

    return fetch_many_async(urls, callback=write, errback=log_error, **kwargs)


def test(args):
    parser = ArgumentParser()
    parser.add_argument("--post", action="store_true")
    parser.add_argument("--data", default="")
    parser.add_argument("--cainfo")
    options = parser.parse_args(args)
    url = options.positional
    print(
        fetch(
            url,
            post=options.post,
            data=options.data,
            cainfo=options.cainfo,
        ),
    )


if __name__ == "__main__":
    test(sys.argv[1:])
