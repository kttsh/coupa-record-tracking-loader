import logging
import signal

import pytest

from coupa_record_tracking_loader.stop import StopRequest


def test_first_sigint_sets_flag_second_interrupts(caplog: pytest.LogCaptureFixture) -> None:
    stop = StopRequest()
    original = signal.getsignal(signal.SIGINT)
    with stop.handle_sigint():
        handler = signal.getsignal(signal.SIGINT)
        assert callable(handler)
        with caplog.at_level(logging.WARNING):
            handler(signal.SIGINT, None)
        assert stop.requested()
        assert "ページの区切りで止まり" in caplog.text
        with pytest.raises(KeyboardInterrupt):
            handler(signal.SIGINT, None)
    assert signal.getsignal(signal.SIGINT) is original, "抜けたら元の扱いに戻す"


def test_real_sigint_is_caught() -> None:
    stop = StopRequest()
    with stop.handle_sigint():
        signal.raise_signal(signal.SIGINT)
        assert stop.requested()
