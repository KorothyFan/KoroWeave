# -*- coding: utf-8 -*-
"""KoroWeave Windows application entry point."""
from pathlib import Path
import os
import sys
import traceback


def report_error(error_type, error, tb):
    log_root = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'Vase Studio' / 'logs'
    log_path = log_root / 'error.log'
    detail = ''.join(traceback.format_exception(error_type, error, tb))
    try:
        log_root.mkdir(parents=True, exist_ok=True)
        with log_path.open('a', encoding='utf-8') as stream:
            stream.write(detail + '\n')
    except OSError:
        pass
    try:
        from tkinter import messagebox
        messagebox.showerror('KoroWeave', '程序遇到问题，请重新打开。\n\n错误记录：' + str(log_path))
    except Exception:
        pass


def main():
    if len(sys.argv) == 2 and sys.argv[1] == '--mcp':
        from vase_studio.mcp_server import main as mcp_main
        return mcp_main()
    if len(sys.argv) >= 3 and sys.argv[1] == '--release-check':
        from release_check import run_release_check
        return run_release_check(sys.argv[2])
    from vase_studio.studio_ui import App
    app = App()
    app.root.report_callback_exception = report_error
    app.run()
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        if '--mcp' in sys.argv:
            traceback.print_exception(*sys.exc_info(),file=sys.stderr)
        else:
            report_error(*sys.exc_info())
        sys.exit(1)
