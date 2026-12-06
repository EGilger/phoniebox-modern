# shellcheck shell=bash
# The keys install.sh reads from an --config file. One per line, no indentation:
# load_config_file() matches " key " inside this list, so a leading space or a
# line break inside a key would make that key look unknown.
PB_CONFIG_KEYS="box_name mdns_hostname timezone language home service_user audio_output usb_device_name i2s_overlay bluetooth_mac startup_volume max_volume reader_type spi_bus spi_device pin_rst pin_irq web_port parent_pin samba_enabled samba_user samba_password"
