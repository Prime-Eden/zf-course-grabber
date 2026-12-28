# Course grabber entry point
import sys, os
import webbrowser
import threading
import socket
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
    from tkinter import ttk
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
            root.deiconify()
            messagebox.showerror('课序', str(exc), parent=root)

    def quit_service():
        if messagebox.askokcancel('退出课序', '退出将停止全部监控。请先核对进行中的选课结果。', parent=root):
            root.quit()

    root.title('课序')
    root.iconbitmap(str(Path(__file__).resolve().parent / 'course_grabber/static/kexu.ico'))
    root.resizable(False, False)
    panel = ttk.Frame(root, padding=20)
    panel.pack()
    ttk.Label(panel, text='课序正在本机运行', font=('Microsoft YaHei UI', 13, 'bold')).pack(anchor='w')
    ttk.Label(panel, text=f'{URL}\n关闭网页后，服务仍会运行。', padding=(0, 10)).pack(anchor='w')
    ttk.Button(panel, text='打开课序', command=launch).pack(side='left')
    ttk.Button(panel, text='退出服务', command=quit_service).pack(side='right', padx=(18, 0))
    root.protocol('WM_DELETE_WINDOW', quit_service)
    root.iconify()
    with server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            launch()
            root.mainloop()
        finally:
            server.shutdown()


def start_desktop():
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
