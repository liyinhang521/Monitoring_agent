import pytest
from platform_api.store import Store


def test_nested_helpers_share_transaction_and_rollback(tmp_path):
    s = Store(tmp_path / 'test.db')
    with pytest.raises(ValueError):
        with s.tx() as c:
            s.put('test', 'a', {'id': 'a'}, c)
            assert s.get('test', 'a') == {'id': 'a'}
            with s.tx() as nested:
                s.put('test', 'b', {'id': 'b'}, nested)
            raise ValueError('abort all nested mutations')
    assert s.all('test') == []
