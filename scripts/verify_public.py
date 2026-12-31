"""Read-only post-publish check from the original URL, without cache-busting."""
from __future__ import annotations

import asyncio
import hashlib
import json
import sys

import aiohttp

from assemble import build

ORIGIN = "https://tycofficial.github.io/diannow/"


async def verify():
    expected, prefix = build()
    total = 0
    started = asyncio.get_running_loop().time()
    matched, issues = [], {}
    limit = asyncio.Semaphore(3)

    async def check(key):
        nonlocal total
        relative = "" if key=="index.html" else key
        try:
            async with limit, http.get(ORIGIN+relative, allow_redirects=False) as response:
                if response.status!=200:
                    issues[key] = "HTTP "+str(response.status)
                    return
                if key.endswith(".js") and response.content_type not in {"text/javascript","application/javascript"}:
                    issues[key] = "unexpected module type"
                    return
                if key.endswith(".css") and response.content_type!="text/css":
                    issues[key] = "unexpected stylesheet type"
                    return
                if key.endswith(".html") and response.content_type!="text/html":
                    issues[key] = "unexpected document type"
                    return
                data = await response.read()
                total += len(data)
                if hashlib.sha256(data).digest()!=hashlib.sha256(expected[key]).digest():
                    issues[key] = "content differs"
                else:
                    matched.append(key)
        except (OSError,aiohttp.ClientError,TimeoutError) as problem:
            issues[key] = type(problem).__name__

    timeout = aiohttp.ClientTimeout(total=28,connect=12)
    async with aiohttp.ClientSession(trust_env=False,timeout=timeout,headers={"User-Agent":"Diannow-Release-Check"}) as http:
        await check("index.html")
        if not issues:
            await asyncio.gather(*(check(path) for path in expected if path not in ("index.html",".nojekyll")))
    result = dict(asset=prefix,files=len(expected)-1,matching=len(matched),mismatch=issues,
                  bytes=total,elapsed=round(asyncio.get_running_loop().time()-started,2))
    print(json.dumps(result))
    return 0 if not issues and len(matched)==len(expected)-1 else 1


if __name__=="__main__":
    sys.exit(asyncio.run(verify()))
