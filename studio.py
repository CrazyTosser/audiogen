"""Start the local audiobook studio."""

from studio_app import history, runtime, transfer_api, voice_design, voice_profiles
from studio_app.server import Handler, StudioServer
from studio_app.settings import WINDOWS, load_voices
from studio_app.queue_manager import restore_queue


def main():
    load_voices()
    if not WINDOWS:
        voice_profiles.cleanup()
        voice_design.cleanup()
    host = "127.0.0.1" if WINDOWS else "0.0.0.0"
    with StudioServer((host, 8765), Handler) as server:
        with runtime.lock:
            transfer_api.recover()
            history.recover()
        restore_queue()
        server.serve_forever()


if __name__ == "__main__":
    main()
