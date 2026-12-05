"""Browser startup shared by the Xiaohongshu and WeChat session runners."""

INSTALL_BROWSER_MESSAGE = (
    "未找到可用浏览器。请安装 Google Chrome，或在运行 Easel 的 Python 环境中执行 "
    "python -m playwright install chromium，然后重试。"
)


class BrowserUnavailable(RuntimeError):
    def __init__(self):
        super().__init__(INSTALL_BROWSER_MESSAGE)


def launch_persistent_context(chromium, profile, **options):
    """Use Playwright's Chrome channel if its bundled executable is missing."""
    try:
        return chromium.launch_persistent_context(profile, **options)
    except Exception as error:
        # Keep explicit CloakBrowser and Chrome/Edge selections, and report
        # actual launch failures without masking them with another browser.
        if ("executable_path" in options or "channel" in options
                or "Executable doesn't exist at" not in str(error)):
            raise

    try:
        return chromium.launch_persistent_context(profile, channel="chrome", **options)
    except Exception as error:
        if "Chromium distribution 'chrome' is not found" in str(error):
            raise BrowserUnavailable() from error
        raise
