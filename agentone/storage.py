"""Object storage (RGW S3) and per-user workspace files (CephFS)."""
import datetime
import hashlib
import hmac
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from . import config


def _sign(key, msg):
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


class S3:
    def __init__(self, endpoint=None, access=None, secret=None, region="us-east-1"):
        self.endpoint = (endpoint or config.S3_ENDPOINT).rstrip("/")
        self.access = access or config.S3_ACCESS_KEY
        self.secret = secret or config.S3_SECRET_KEY
        self.region = region
        self.host = urllib.parse.urlsplit(self.endpoint).netloc

    def _request(self, method, bucket, key="", query=None, body=b"", ctype=None):
        now = datetime.datetime.now(datetime.timezone.utc)
        amzdate = now.strftime("%Y%m%dT%H%M%SZ")
        date = now.strftime("%Y%m%d")
        payload_hash = hashlib.sha256(body).hexdigest()
        uri = "/" + bucket + ("/" + urllib.parse.quote(key, safe="/-_.~") if key else "")
        qs = urllib.parse.urlencode(sorted((query or {}).items()), quote_via=urllib.parse.quote)
        canonical_headers = ("host:" + self.host + "\n"
                             "x-amz-content-sha256:" + payload_hash + "\n"
                             "x-amz-date:" + amzdate + "\n")
        signed = "host;x-amz-content-sha256;x-amz-date"
        canonical = "\n".join([method, uri, qs, canonical_headers, signed, payload_hash])
        scope = date + "/" + self.region + "/s3/aws4_request"
        to_sign = "\n".join(["AWS4-HMAC-SHA256", amzdate, scope,
                             hashlib.sha256(canonical.encode()).hexdigest()])
        key_s = _sign(_sign(_sign(_sign(("AWS4" + self.secret).encode(), date),
                                 self.region), "s3"), "aws4_request")
        sig = hmac.new(key_s, to_sign.encode(), hashlib.sha256).hexdigest()
        headers = {
            "Host": self.host,
            "x-amz-date": amzdate,
            "x-amz-content-sha256": payload_hash,
            "Authorization": ("AWS4-HMAC-SHA256 Credential=" + self.access + "/" + scope
                              + ", SignedHeaders=" + signed + ", Signature=" + sig),
        }
        if ctype:
            headers["Content-Type"] = ctype
        url = self.endpoint + uri + (("?" + qs) if qs else "")
        req = urllib.request.Request(url, data=body if method in ("PUT", "POST") else None,
                                     headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def ensure_bucket(self, bucket):
        status, _ = self._request("PUT", bucket)
        return status in (200, 409)

    def put(self, bucket, key, data, ctype="application/octet-stream"):
        status, body = self._request("PUT", bucket, key, body=data, ctype=ctype)
        if status != 200:
            raise RuntimeError("S3 put failed: %s %s" % (status, body[:200]))
        return True

    def get(self, bucket, key):
        status, body = self._request("GET", bucket, key)
        if status == 404:
            return None
        if status != 200:
            raise RuntimeError("S3 get failed: %s" % status)
        return body

    def delete(self, bucket, key):
        status, _ = self._request("DELETE", bucket, key)
        return status in (200, 204, 404)

    def list(self, bucket, prefix=""):
        keys = []
        continuation = None
        seen = set()
        while True:
            query = {"list-type": "2", "prefix": prefix}
            if continuation:
                query["continuation-token"] = continuation
            status, body = self._request("GET", bucket, query=query)
            if status == 404:
                return keys
            if status != 200:
                raise RuntimeError("S3 list failed: %s" % status)
            root = ET.fromstring(body)
            ns = "{http://s3.amazonaws.com/doc/2006-03-01/}"
            keys.extend(e.text for e in root.iter(ns + "Key"))
            if root.findtext(ns + "IsTruncated") != "true":
                return keys
            continuation = root.findtext(ns + "NextContinuationToken")
            if not continuation or continuation in seen:
                raise RuntimeError("S3 list continuation invalid")
            seen.add(continuation)
