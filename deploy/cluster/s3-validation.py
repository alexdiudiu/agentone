"""Create platform artifact buckets and verify RGW S3 without logging credentials."""
import datetime
import hashlib
import hmac
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid

endpoint = os.environ['S3_ENDPOINT'].rstrip('/')
access = os.environ['AWS_ACCESS_KEY_ID']
secret = os.environ['AWS_SECRET_ACCESS_KEY']
region = 'us-east-1'
host = urllib.parse.urlsplit(endpoint).netloc


def sign(key, value):
    return hmac.new(key, value.encode(), hashlib.sha256).digest()


def request(method, path, body=b''):
    now = datetime.datetime.now(datetime.timezone.utc)
    date = now.strftime('%Y%m%d')
    amzdate = now.strftime('%Y%m%dT%H%M%SZ')
    payload_hash = hashlib.sha256(body).hexdigest()
    uri = urllib.parse.quote(path, safe='/-_.~')
    headers = {'Host': host, 'x-amz-date': amzdate, 'x-amz-content-sha256': payload_hash}
    signed_headers = 'host;x-amz-content-sha256;x-amz-date'
    canonical_headers = ('host:' + host + '\nx-amz-content-sha256:' + payload_hash
                         + '\nx-amz-date:' + amzdate + '\n')
    canonical = '\n'.join([method, uri, '', canonical_headers, signed_headers, payload_hash])
    scope = date + '/' + region + '/s3/aws4_request'
    to_sign = '\n'.join(['AWS4-HMAC-SHA256', amzdate, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = sign(sign(sign(sign(('AWS4' + secret).encode(), date), region), 's3'), 'aws4_request')
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    headers['Authorization'] = ('AWS4-HMAC-SHA256 Credential=' + access + '/' + scope
                                + ', SignedHeaders=' + signed_headers + ', Signature=' + signature)
    req = urllib.request.Request(endpoint + uri, data=body if method in ('PUT', 'POST') else None,
                                 headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


for bucket in ['cube-artifacts', 'cube-ops']:
    status, result = request('PUT', '/' + bucket)
    assert status == 200 or (status == 409 and b'BucketAlreadyOwnedByYou' in result), (bucket, status, result[:200])
    print('BUCKET_READY', bucket, flush=True)
path = '/cube-artifacts/validation/' + uuid.uuid4().hex
payload = b'agentone-ceph-rgw-validation-' + uuid.uuid4().hex.encode()
assert request('PUT', path, payload)[0] == 200
status, actual = request('GET', path)
assert status == 200 and actual == payload
assert request('DELETE', path)[0] == 204
assert request('GET', path)[0] == 404
print('S3_PUT_GET_DELETE_PASSED', flush=True)
