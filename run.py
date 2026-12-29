# Course grabber entry point
import sys, os
import webbrowser
import threading
import socket
import ctypes
from ctypes import wintypes
from http.client import HTTPConnection, HTTPException
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'course_grabber'))
HOST, PORT = '127.0.0.1', 5000
URL = f'http://{HOST}:{PORT}/'


def existing_service():
    """Only open the local course assistant, never an unrelated service on this port."""
    # On Windows, connecting to a free port can time out before it reports refusal.
    with socket.socket() as probe:
        try:
            probe.bind((HOST, PORT))
            return False
        except OSError:
            pass
    conn = HTTPConnection(HOST, PORT, timeout=2)
    try:
        conn.request('GET', '/')
        response = conn.getresponse()
        if response.status != 200 or '<title>课序 · 选课助手</title>'.encode() not in response.read(2048):
            raise RuntimeError(f'端口 {PORT} 正被其他程序使用，请先释放端口。')
        return True
    except (OSError, HTTPException) as exc:
        raise RuntimeError('本地端口没有正常响应，请检查已启动的课序服务。') from exc
    finally:
        conn.close()


def open_page():
    if not webbrowser.open(URL):
        raise RuntimeError(f'无法自动打开浏览器，请手动访问 {URL}')


def desktop(root, messagebox):
    import tkinter as tk
    if existing_service():
        open_page()
        return
    from werkzeug.serving import make_server
    from app import app
    try:
        server = make_server(HOST, PORT, app, threaded=True)
    except SystemExit as exc:
        if existing_service():
            open_page()
            return
        raise RuntimeError(f'无法启动课序，请检查端口 {PORT} 是否已被其他程序占用。') from exc

    def launch():
        try:
            open_page()
        except (OSError, RuntimeError) as exc:
            keep_open()
            root.deiconify()
            messagebox.showerror('课序', str(exc), parent=root)

    def quit_service():
        keep_open()
        if messagebox.askokcancel('退出课序', '退出将停止全部监控。请先核对进行中的选课结果。', parent=root):
            root.quit()

    root.title('课序 · 本地服务')
    root.iconbitmap(str(Path(__file__).resolve().parent / 'course_grabber/static/kexu.ico'))
    root.resizable(False, False)
    scale = root.winfo_fpixels('1i') / 96
    def px(value):
        return round(value * scale)

    font = 'Microsoft YaHei UI'
    ink, paper = '#172b47', '#f5f8fc'
    header = tk.Frame(root, bg=ink, padx=px(24), pady=px(18))
    header.pack(fill='x')
    tk.Label(header, text='课序已启动', font=(font, 17, 'bold'), bg=ink, fg='white').pack(side='left')
    tk.Label(header, text='●  服务运行中', font=(font, 11), bg=ink, fg='#94ead2').pack(side='right')
    panel = tk.Frame(root, bg=paper, padx=px(24), pady=px(20))
    panel.pack(fill='x')
    tk.Label(panel, text=URL, font=('Consolas', 14), bg=paper, fg=ink).pack(anchor='w')
    tk.Label(panel, text='关闭网页后，课序仍在后台运行。', font=(font, 11),
             bg=paper, fg='#465f7b').pack(anchor='w', pady=(px(4), px(18)))
    for title, action, bg, fg in [('打开课序', launch, '#1757ad', 'white'),
                                 ('退出服务', quit_service, '#e2e9f2', ink)]:
        button = tk.Button(panel, text=title, command=action, font=(font, 11, 'bold'), relief='flat',
                           bg=bg, fg=fg, cursor='hand2', padx=px(24), pady=px(7), bd=0)
        button.pack(side='left', padx=(0, px(12)) if action is launch else 0, fill='x', expand=True)

    note = tk.Label(root, text='3 秒后最小化到任务栏 · 点击窗口保持展开',
                    font=(font, 10), bg=paper, fg='#526680', pady=px(8))
    note.pack(fill='x')
    def keep_open(event=None):
        root.after_cancel(timer)
        root.attributes('-topmost', False)
        note.config(text='从任务栏打开此窗口，可重新打开网页或退出。')

    def minimize():
        keep_open()
        root.iconify()

    root.protocol('WM_DELETE_WINDOW', quit_service)
    root.update_idletasks()
    width = max(px(394), root.winfo_reqwidth())
    root.geometry(f'{width}x{root.winfo_reqheight()}')
    area = wintypes.RECT()
    if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(area), 0):
        x = max(0, area.right - width - px(30))
        y = max(0, area.bottom - root.winfo_reqheight() - px(70))
        root.geometry(f'+{x}+{y}')
    with server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            root.attributes('-topmost', True)
            root.deiconify()
            timer = root.after(3000, minimize)
            root.bind('<ButtonPress>', keep_open)
            root.bind('<KeyPress>', keep_open)
            root.after_idle(launch)
            root.mainloop()
        finally:
            server.shutdown()


def start_desktop():
    # Set DPI awareness before Tk creates its first native window.
    ctypes.windll.user32.SetProcessDPIAware()
    import tkinter as tk
    from tkinter import messagebox
    root = tk.Tk()
    root.withdraw()
    try:
        desktop(root, messagebox)
    except Exception as exc:
        messagebox.showerror('课序启动失败', f'{exc}\n请使用原 BAT 查看启动信息。', parent=root)
    finally:
        root.destroy()


def main():
    if '--desktop' in sys.argv[1:]:
        start_desktop()
        return
    from app import app
    url = URL
    if '--offline' in sys.argv[1:]:
        url += '?offline=1'
    print('Starting web server at', url)
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host=HOST, port=PORT, debug=False)


if __name__ == '__main__':
    main()
