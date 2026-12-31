import asyncio
import secrets
import subprocess
import sys
import time

import numpy as np

from engine.surface import Surface,eligible,relative,affinity,resembles,sample
from engine.capture import Capture
from engine.layout import Target
from engine import windows as win


async def check():
    win.enable_dpi()
    token = secrets.token_hex(3)
    child = await asyncio.create_subprocess_exec(sys.executable,"-m","tests.window","--seconds","14","--token",token,
                    creationflags=subprocess.CREATE_NO_WINDOW,stdout=subprocess.PIPE)
    app = None
    try:
        for _ in range(65):
            await asyncio.sleep(.1)
            app = next((item for item in win.windows() if item.title.endswith(token)),None)
            if app:
                break
        assert app
        await asyncio.sleep(.45)
        x = win.U()
        print("eligible",eligible(app),app.available(),"foreground",win.foreground()==app.hwnd,
              "affinity",affinity(app.hwnd,win.c.byref(x)),x.value,"inner",relative(app))
        cap = Capture(Target("window",app=app),60,lambda:True,"WGC")
        await asyncio.to_thread(cap.start)
        try:
            await asyncio.sleep(.6)
            print("direct",cap.direct,"frame size",cap.target_size,"reference",cap.reference.shape)
            with Surface(relative(app),app.hwnd) as dc:
                for i in range(5):
                    arr = sample(dc.read())
                    ref = cap.reference
                    if arr.shape!=ref.shape:
                        print("shape mismatch",arr.shape,ref.shape)
                        break
                    diff = np.abs(ref.astype(np.int16)-arr)
                    print(resembles(arr,ref),"mean",diff.mean().round(1),"chg",round((diff>32).mean(),3),
                          "range",int(arr.max())-int(arr.min()))
                    await asyncio.sleep(.28)
        finally:
            await cap.end()
    finally:
        if app and app.available():
            win.post(app.hwnd,0x10,0,0)
        await asyncio.wait_for(child.wait(),16)


if __name__=="__main__":
    asyncio.run(check())
