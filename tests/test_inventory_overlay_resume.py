"""Disabling login OCR must survive a relaunch and a delayed login callback."""
from unittest.mock import Mock

import pytest

from pojun import hub_inventory


@pytest.mark.parametrize("previous", ["1", "each_login"])
def test_no_automatic_inventory_scan_after_disable(previous, monkeypatch):
    monkeypatch.setattr(hub_inventory, "scanner_available", lambda: True)
    monkeypatch.setattr(hub_inventory, "equipped_coverage", lambda *_: None)
    store = Mock()
    settings = {"inventory.scan_on_login": previous}
    store.get_state.side_effect = settings.get
    store.set_state.side_effect = settings.__setitem__
    scan = hub_inventory.HubInventory(store, lambda: "", lambda: True)
    assert scan.enabled and scan.configure(False)["ok"]
    identity = ("111222333", 1, 2)
    for service in (scan, hub_inventory.HubInventory(store, lambda: "", lambda: True)):
        assert not service.enabled and not service.each_login
        service._run = Mock()
        service.after_login(*identity, {"status": "not_found"})
        assert not service.start(identity)["ok"]
        service._run.assert_not_called()
