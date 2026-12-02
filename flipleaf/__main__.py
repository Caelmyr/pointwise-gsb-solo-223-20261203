from os import environ

from .web import create_app


if __name__=="__main__":
    create_app().run(host=environ.get("FLIPLEAF_HOST","127.0.0.1"),
                     port=int(environ.get("FLIPLEAF_HTTP","20626")),debug=False,threaded=True)
