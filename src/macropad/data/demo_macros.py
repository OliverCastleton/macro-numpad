"""Example Python macros. Referenced from the config as ``demo_macros:<function>``.

Each function receives a :class:`macropad.actions.MacroContext` plus any
``args:`` from the config as keyword arguments. Available helpers:

    ctx.keys("ctrl+shift+p")      ctx.type("text")       ctx.key("shift", True)
    ctx.shell("cmd", wait=True)   ctx.sleep(50)          ctx.switch_profile("video")
    ctx.window  (app, title, pid, bundle_id, app_name)   ctx.profile (name)
"""

from datetime import datetime


def clipboard_timestamp(ctx):
    """Type an ISO timestamp into the focused app."""
    ctx.type(datetime.now().strftime("%Y-%m-%d %H:%M"))


def wrap_selection(ctx, left="(", right=")"):
    """Cut the selection and re-type it wrapped (uses the clipboard)."""
    ctx.keys("mod+x")
    ctx.sleep(60)
    ctx.type(left)
    ctx.keys("mod+v")
    ctx.type(right)


def describe_window(ctx):
    print(f"[macro] profile={ctx.profile} window={ctx.window}")
