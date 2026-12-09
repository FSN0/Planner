from app.services.notification_dispatch_service import parse_extra_emails


def test_parse_extra_emails():
    assert parse_extra_emails('A@x.es, b@y.com; a@x.es  nope c@z.org') == ['a@x.es', 'b@y.com', 'c@z.org']
    assert parse_extra_emails('') == []
    assert parse_extra_emails(None) == []
