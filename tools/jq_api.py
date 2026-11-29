import json, sys, urllib.request, os, time
BT = "f2f1bf022882069d8dc38320f5f56638"
COOKIE = open('/tmp/jq_cookie.txt').read().strip()
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
BASE = "https://www.joinquant.com"

def get(path, params=None, raw=False):
    q = ""
    if params:
        q = "?" + "&".join(f"{k}={urllib.parse.quote(str(v))}" for k,v in params.items())
    req = urllib.request.Request(BASE+path+q, headers={"Cookie":COOKIE,"User-Agent":UA,"Referer":f"{BASE}/algorithm/backtest/detail?backtestId={BT}","X-Requested-With":"XMLHttpRequest"})
    with urllib.request.urlopen(req, timeout=60) as r:
        body = r.read()
    return body if raw else json.loads(body.decode('utf-8','replace'))

if __name__ == "__main__":
    ep = sys.argv[1]
    params = dict(a.split('=',1) for a in sys.argv[2:])
    d = get(ep, params)
    print(json.dumps(d, ensure_ascii=False)[:1200])
