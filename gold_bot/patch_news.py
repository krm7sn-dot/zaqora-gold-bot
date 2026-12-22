"""Deprecated legacy patcher.

The original script modified a hard-coded Termux path at runtime. The maintained
news implementation is already in news_filter.py; this file intentionally does nothing.
"""
if __name__ == "__main__":
    print("No patch required: news_filter.py is the source of truth.")
