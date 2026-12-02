import sys


def main() -> int:
    if sys.argv[1:2] in (["_asr"], ["_online"], ["_bundled_translate"]):
        from .cli import main as cli
        return cli()
    smoke_test = sys.argv[1:] == ["--smoke-test"]
    try:
        from .desktop_window import launch
    except ImportError as error:
        print(f"无法启动桌面界面，请安装 [desktop] 扩展：{error}", file=sys.stderr)
        return 1
    return launch(smoke_test=smoke_test)
