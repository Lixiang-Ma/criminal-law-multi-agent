# -*- coding: utf-8 -*-
"""API 端点验证脚本：测试 health / login / query / mermaid 全流程"""
import json, time, urllib.request, urllib.error

BASE = "http://127.0.0.1:8231/api/v1"

def wait_ready(timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(f"{BASE}/health", timeout=3) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(1)
    return False

def post(path, body, token=None):
    data = json.dumps(body).encode("utf-8")
    hdr = {"Content-Type": "application/json"}
    if token:
        hdr["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{BASE}{path}", data=data, headers=hdr, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))

def get(path, token=None):
    """返回 (状态码, 响应体)。/mermaid 是纯文本（text/plain），不是 JSON，其余接口是 JSON。"""
    hdr = {}
    if token:
        hdr["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{BASE}{path}", headers=hdr, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, decode(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, decode(e.read().decode("utf-8"))

def decode(raw):
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw

print("等待服务就绪...")
if not wait_ready():
    print("FAIL: 服务 60s 内未就绪")
    raise SystemExit(1)
print("OK: 服务已就绪")

# 1. health
print("\n[1] GET /health (公开端点)")
st, h = get("/health")
# /health 返回的是裸对象（不带 code/data 信封），见 app/api/service.py 的 health()
status_field = h.get("status") if isinstance(h, dict) else None
print(f"  status={st} status_field={status_field}")
print(f"  {'PASS' if st==200 and status_field in ('ok', 'degraded') else 'FAIL'}")

# 2. 未认证访问 /query 应 401
print("\n[2] POST /query 未携带 token (应 401)")
st, q = post("/query", {"query": "刑法第234条"})
print(f"  status={st} code={q.get('code')}")
print(f"  {'PASS' if st==401 else 'FAIL'}")

# 3. 登录获取 JWT
print("\n[3] POST /auth/login (admin / Admin@123456)")
st, login = post("/auth/login", {"username": "admin", "password": "Admin@123456"})
print(f"  status={st} code={login.get('code')}")
token = (login.get("data") or {}).get("access_token", "")
print(f"  token={'已获取(' + str(len(token)) + '字符)' if token else '未获取'}")
print(f"  {'PASS' if st==200 and token else 'FAIL'}")

if token:
    # 4. /auth/me
    print("\n[4] GET /auth/me (带 token)")
    st, me = get("/auth/me", token=token)
    print(f"  status={st} user={me.get('data',{}).get('username')} role={me.get('data',{}).get('role')} tenant={me.get('data',{}).get('tenant_id')}")
    print(f"  {'PASS' if st==200 and me.get('data',{}).get('username')=='admin' else 'FAIL'}")

    # 5. /mermaid
    print("\n[5] GET /mermaid (Graph 拓扑，纯文本)")
    st, mer = get("/mermaid", token=token)
    mer = mer if isinstance(mer, str) else ""
    print(f"  status={st} mermaid长度={len(mer)}")
    print(f"  {'PASS' if st==200 and 'flowchart' in mer else 'FAIL'}")

    # 6. /query 检索类 (精确定位，不触发 case search)
    print("\n[6] POST /query 刑法第234条内容 (检索类，带 token)")
    st, q = post("/query", {"query": "刑法第二百三十四条的具体内容是什么？"}, token=token)
    ans = (q.get("data") or {}).get("answer", "")
    print(f"  status={st} code={q.get('code')} intent={q.get('data',{}).get('intent')}")
    print(f"  answer预览: {ans[:80]}...")
    print(f"  {'PASS' if st==200 and q.get('code')==0 and ans else 'FAIL'}")

print("\n验证完成")
