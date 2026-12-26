# Course grabber entry point
import sys, os
import webbrowser
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'course_grabber'))


def main():
    from app import app
    url = 'http://127.0.0.1:5000/'
    if '--offline' in sys.argv[1:]:
        url += '?offline=1'
    print('Starting web server at', url)
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host='127.0.0.1', port=5000, debug=False)


if __name__ == '__main__':
    main()
