"""A private, non-networked calibration window with measurable moving content."""
from __future__ import annotations

import argparse
import os
import time
import tkinter as tk

from engine.windows import enable_dpi


def show(seconds, width, height, freeze, token):
    enable_dpi()
    root = tk.Tk()
    if os.environ.get("PRO_LARGE")=="1":
        root.maxsize(3200,3200)
    root.title("远程窗口适配测试 · Diannow Pro · "+token)
    root.geometry(f"{width}x{height}+22+34")
    if os.environ.get("PRO_HANDOFF")=="1":
        print("chart-process",os.getpid(),flush=True)
    root.configure(bg="#17191e")
    surface = tk.Canvas(root,bg="#191c22",highlightthickness=0)
    surface.pack(fill="both", expand=True)
    rows = []
    for i in range(68):
        number = surface.create_text(32,0,anchor="w",font=("Consolas",11),fill="#8894a2",text=str(i+1).zfill(2))
        sample = surface.create_text(82,0,anchor="w",font=("Microsoft YaHei UI",11),
                                     fill=["#f2f4f7","#bdc4d2","#d8dce1","#9eddbd"][i%4],
                                     text="")
        rows.append((number,sample))
    marker = surface.create_rectangle(0,0,8,height,fill="#94ebbe",outline="")
    surface.create_rectangle(0,0,3840,66,fill="#242932",outline="")
    header = surface.create_text(26,30,text="Motion",font=("Segoe UI",16,"bold"),anchor="w",fill="#ffffff")
    counter = surface.create_text(580,32,anchor="e",font=("Consolas",13),fill="#2be291")
    signal = surface.create_rectangle(240,9,282,52,fill="#2072dc",outline="")
    base = time.perf_counter()
    frame = 0
    paused = False
    prior = (0,0)

    def render():
        nonlocal frame, paused, prior
        now = time.perf_counter()-base
        if now>=seconds:
            root.destroy()
            return
        pause = freeze and seconds*.28 < now < seconds*.60
        if not pause:
            w,h = max(200,surface.winfo_width()),max(180,surface.winfo_height())
            count = min(len(rows),h//38+3)
            if prior!=(w,h):
                for i,(number,sample) in enumerate(rows):
                    text = ("实时窗口与键盘响应测试","传输只保留最新的画面","切换清晰度时保持字号","按窗口比例调整布局","测试直连与断线恢复")[i%5]
                    repeat = "    /    " + text + "    ·    0123456789"
                    surface.itemconfigure(number,state="normal" if i<count else "hidden")
                    surface.itemconfigure(sample,state="normal" if i<count else "hidden",text=text + repeat*max(0,(w-368)//398))
                prior = w,h
            for index,(number,sample) in enumerate(rows[:count]):
                y = (index*38-round(now*296))%((h//38+3)*38)-38
                surface.coords(number,26,y)
                surface.coords(sample,79,y)
            x = round(now*411)%(w+45)-45
            surface.coords(marker,x,66,x+6,h)
            surface.itemconfigure(header,text="Diannow Pro")
            surface.coords(counter,w-18,32)
            surface.itemconfigure(counter,text=('#' if w<430 else 'Frame ')+str(frame))
            frame += 1
        if paused!=pause:
            surface.itemconfigure(signal,fill="#ff2222" if pause else "#00ff33")
            print("marker",int(time.time()*1000),flush=True)
            print("paused",bool(pause),flush=True)
            paused = pause
        root.after(9 if not pause else 60,render)

    def key(event):
        if event.keysym=="F8":
            print("key-time",time.time_ns()//1000000,flush=True)
            print("F8 received",flush=True)

    root.bind("<KeyPress>",key)
    def click(event):
        print("click received",flush=True)
        if os.environ.get("PRO_CHECK_EDGE")=="1":
            print("chart",event.x+event.widget.winfo_rootx(),event.y+event.widget.winfo_rooty(),flush=True)
    root.bind("<Button-1>",click)
    if os.environ.get("PRO_CHECK_EDGE")=="1":
        root.bind("<ButtonRelease-1>",lambda _:print("released",flush=True))
    if os.environ.get("PRO_GESTURE_NATIVE")=="1":
        root.bind("<MouseWheel>",lambda e:print("wheel",e.delta,flush=True))
        root.bind("<Button-3>",lambda _:print("right-down",flush=True))
        root.bind("<ButtonRelease-3>",lambda _:print("right-up",flush=True))
        root.bind("<B1-Motion>",lambda _:print("held-motion",flush=True))
        root.bind("<ButtonRelease-1>",lambda _:print("left-up",flush=True))
    root.after(60,render)
    root.mainloop()
    print("drawn",frame,round(frame/(time.perf_counter()-base),2),flush=True)


if __name__=="__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--seconds",type=float,default=18)
    p.add_argument("--width",type=int,default=930)
    p.add_argument("--height",type=int,default=530)
    p.add_argument("--freeze",action="store_true")
    p.add_argument("--token",default="test")
    show(**vars(p.parse_args()))
