"""Start the local-only Agent Framework web UI and HTTP/SSE API server."""
import argparse
from pathlib import Path

from api.run_manager import RunManager
from api.server import create_server


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765, help="Localhost port (default: 8765)")
    parser.add_argument("--runs-dir", default="runs", help="Checkpoint/metrics directory (default: runs)")
    parser.add_argument("--versions-dir", default="versions", help="Local Git history directory (default: versions)")
    parser.add_argument("--token", default=None, help="Optional API bearer token for extra local protection")
    args = parser.parse_args()

    manager = RunManager(
        project_root=Path(__file__).resolve().parent,
        runs_dir=args.runs_dir,
        versions_dir=args.versions_dir,
    )
    server = create_server(
        host="127.0.0.1",
        port=args.port,
        run_manager=manager,
        api_token=args.token,
    )
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Agent Framework UI running at {url} (bound to 127.0.0.1 only)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server...", flush=True)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
