"""Render frames from the Windows host's private camera preview pipe."""
import os
import sys
import threading
import tkinter as tk


def main():
    root = tk.Tk()
    root.title('DIANNOW · 远程设备摄像头')
    root.configure(bg='#151d27')
    root.geometry('520x365')
    root.attributes('-topmost', True)
    photo = tk.Label(root, text='等待摄像头画面', bg='#151d27', fg='#ebf0f7')
    photo.pack(expand=True, fill='both', padx=8, pady=8)
    tk.Button(root, text='关闭预览', command=root.destroy).pack(pady=(0, 8))

    latest = None
    lock = threading.Lock()
    ended = threading.Event()
    first = True

    def read_exact(length):
        data = bytearray()
        while len(data) < length:
            block = os.read(sys.stdin.fileno(), length - len(data))
            if not block:
                raise EOFError
            data.extend(block)
        return bytes(data)

    def receive():
        nonlocal latest
        try:
            while True:
                length = int.from_bytes(read_exact(4), 'little')
                if not 0 < length <= 500 * 305 * 3 + 40:
                    return
                image = read_exact(length)
                with lock:
                    latest = image
        except (OSError, EOFError):
            pass
        finally:
            ended.set()

    def paint():
        nonlocal first, latest
        if ended.is_set():
            root.destroy()
            return
        with lock:
            image, latest = latest, None
        if image is not None:
            photo.image = tk.PhotoImage(master=root, data=image, format='PPM')
            photo.configure(image=photo.image, text='')
            if first:
                sys.stdout.buffer.write(b'visible\n')
                sys.stdout.buffer.flush()
                first = False
        root.after(35, paint)

    threading.Thread(target=receive, daemon=True).start()
    root.after(0, paint)
    root.mainloop()


if __name__ == '__main__':
    main()
