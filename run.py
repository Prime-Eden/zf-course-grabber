# Course grabber entry point
import sys, os
import webbrowser
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'course_grabber'))
from auth import JW_Session  # noqa: E402


def main():
    print('=== Course Grabber ===')
    print('登录方式：直连 requests（无需滑块验证码）')

    jw = JW_Session()
    start_web(jw)


def start_web(jw):
    print('Starting web server at http://127.0.0.1:5000')
    from app import app
    threading.Timer(1.0, lambda: webbrowser.open('http://127.0.0.1:5000')).start()
    app.run(host='127.0.0.1', port=5000, debug=False)


if __name__ == '__main__':
    main()
