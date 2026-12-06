"""Show a short on-screen receipt for a completed DIANNOW upload."""
import os
from pathlib import Path
import sys
import tkinter as tk


def main():
    path=Path(sys.argv[1])
    window=tk.Tk()
    window.title('DIANNOW · 文件已收到')
    window.configure(bg='#13202b')
    window.resizable(False,False)
    window.attributes('-topmost',True)
    width,height=380,162
    window.geometry(f'{width}x{height}+{max(0,window.winfo_screenwidth()-width-30)}+52')
    tk.Label(window,text='文件已收到',font=('Microsoft YaHei UI',15,'bold'),
             fg='#e0f4fc',bg='#13202b').pack(anchor='w',padx=18,pady=(14,3))
    tk.Label(window,text=path.name,wraplength=340,justify='left',font=('Microsoft YaHei UI',10),
             fg='#bfd1dc',bg='#13202b').pack(anchor='w',padx=18)
    tk.Button(window,text='打开保存位置',command=lambda:os.startfile(str(path.parent)),
              font=('Microsoft YaHei UI',10)).pack(anchor='w',padx=18,pady=10)
    window.after(18000,window.destroy)
    window.mainloop()


if __name__=='__main__':
    main()
