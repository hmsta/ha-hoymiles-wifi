def device_info_fields(device_info):
    """Read the populated fields on both DeviceInfo representations."""
    return device_info if isinstance(device_info, dict) else device_info.as_dict()


def get_device(registry, identifier, entry_id):
    """Look up a device using the registry API available in the test runtime."""
    if hasattr(registry, "async_get_device_by_identifier"):
        return registry.async_get_device_by_identifier(identifier, entry_id)
    return registry.async_get_device(identifiers={identifier})


def device_owner_ids(device):
    """Return a device's config entry IDs on either registry version."""
    if hasattr(device, "config_entry_id"):
        return {device.config_entry_id}
    return device.config_entries
