"""Sinovlarda tashqi tarmoq yopiq (tests/__main__.py): har qanday chiquvchi ulanish — xato, localhost — ruxsat."""

import socket


def _blocked(fn) -> bool:
    try:
        fn()
    except RuntimeError as e:
        return "taqiqlangan" in str(e)
    return False


def test_tashqi_ulanish_taqiqlangan():
    def raw():
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 53))

    def raw_ex():
        with socket.socket() as s:
            s.connect_ex(("8.8.8.8", 53))
    assert _blocked(lambda: socket.create_connection(("8.8.8.8", 53), timeout=1))
    assert _blocked(raw) and _blocked(raw_ex)
    assert _blocked(lambda: socket.getaddrinfo("api.voicelab.uz", 443))


def test_localhost_ruxsat():
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass
    assert socket.getaddrinfo("localhost", 80)          # nom ham ruxsat (ulanish emas — Windows'da ::1 birinchi)
