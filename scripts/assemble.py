"""Build two byte-identical static roots for GitHub Pages and the installed tree."""
import argparse
import hashlib
import json
import re
import sys
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from engine import RELEASE

CLIENT = ROOT/"client"
PUBLISHED = ("index.html","studio.css","emblem.svg","graphics.js","input.js","main.js",
             "panels.js","portal.js","session.js","playout.js","display.js","tools.js","transfers.js","usage.js")


def startup(content):
    """Ship the app in the first response. Do not wait for a chain of imports."""
    compiler = ROOT/"node_modules"/"esbuild"/"package.json"
    if not compiler.is_file():
        raise RuntimeError("Run npm ci --ignore-scripts before building the static app")
    script = """const esbuild = require('esbuild')
const out = esbuild.buildSync({entryPoints:['client/main.js'],bundle:true,
  platform:'browser',target:'es2020',format:'iife',charset:'utf8',minify:true,
  legalComments:'inline',write:false,logLevel:'error'})
process.stdout.write(out.outputFiles[0].contents)
"""
    bundle = subprocess.check_output(["node","-e",script],cwd=ROOT,timeout=75,
                                    creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    css = content["studio.css"]
    if b"</script" in bundle.lower() or b"</style" in css.lower() or b"<!--" in bundle:
        raise ValueError("Unsafe inline source in the web build")
    html = content["index.html"]
    begin = html.index(b'  <link rel="stylesheet"')
    end = html.index(b'</head>',begin)
    content["index.html"] = (html[:begin]+b'  <style data-studio>'+css+b'</style>\n'
        b'  <script type="module" data-entry="__ASSET__/main.js">'+bundle+b'</script>\n'+html[end:])
    content["main.js"] = bundle


def build():
    record = json.loads((ROOT/"public-directory.json").read_text(encoding="utf8"))
    assert set(record)=={"host","publicKey","authEpoch","captchaRequired"} and record["captchaRequired"] is True
    assert re.fullmatch(r"dn24-[a-f0-9]{32}",record["host"])
    assert re.fullmatch(r"[\w-]{87}",record["publicKey"])
    assert re.fullmatch(r"[0-9a-f]{32}",record["authEpoch"])
    content = {key:(CLIENT/key).read_bytes().replace(b"\r\n",b"\n") for key in PUBLISHED}
    startup(content)
    digest = hashlib.sha256(b"".join(content.values())).hexdigest()[:12]
    prefix = "pro-"+digest
    files = {"assets/"+prefix+"/"+name:value for name,value in content.items() if name!="index.html"}
    # The cached v120 updater verifies a build and two public resource
    # names in the canonical HTML before it will reload. Export its index
    # as inert metadata. No previous scripts are loaded in the new page.
    compatibility = (f"<!-- v120 update manifest · const VIEWER_BUILD={RELEASE}; "
                     f"./wifi/window-scene.js?v={RELEASE} ./wifi/glass.js?v={RELEASE} -->").encode()
    entry = content["index.html"].replace(b"</head>",compatibility+b"\n</head>")
    landing = (CLIENT/"upgrade.js").read_bytes().replace(b"\r\n",b"\n")
    encode = lambda d: (json.dumps(d,separators=(",",":"))+"\n").encode()
    files.update({
        "index.html":entry.replace(b"__ASSET__",("./assets/"+prefix).encode()),
        ".nojekyll":b"",
        "version.json":encode(dict(build=str(RELEASE),entry="./",schema=2,asset=digest)),
        "wifi/host-directory.json":encode(record),
        "wifi/version.json":encode(dict(build=RELEASE,entry="../",asset=digest)),
        "wifi/index.html":(b'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>Diannow Pro</title>'
                           b'<meta http-equiv="refresh" content="0; url=../"><a href="../">Diannow Pro</a></html>\n')
    })
    for alias in ("mode","window-scene","glass"):
        files[f"wifi/{alias}.js"] = landing
    return files,prefix


def assemble(check=False):
    files,prefix = build()
    for root in (ROOT,ROOT/"docs"):
        for name,data in files.items():
            path = root/name
            if check:
                if not path.is_file() or path.read_bytes().replace(b"\r\n",b"\n")!=data:
                    raise SystemExit("Static build mismatch: "+name)
            else:
                path.parent.mkdir(parents=True,exist_ok=True)
                if not path.exists() or path.read_bytes()!=data:
                    path.write_bytes(data)
        if not check:
            for folder in (root/"assets").glob("pro-*"):
                if (folder.name==prefix or not re.fullmatch(r"pro-[a-f0-9]{12}",folder.name)
                        or folder.is_symlink() or folder.resolve().parent!=(root/"assets").resolve()):
                    continue
                for old in folder.iterdir():
                    if old.name in PUBLISHED and old.is_file() and not old.is_symlink():
                        old.unlink()
                if not list(folder.iterdir()):
                    folder.rmdir()
    print("Diannow Pro",prefix,len(files),"static files per root")


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check",action="store_true")
    assemble(**vars(parser.parse_args()))
