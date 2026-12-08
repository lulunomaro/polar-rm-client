"""COM 口头文件宏定义解析、VT12 8字节头剥离及旧接收端异常恢复单元测试。"""
from __future__ import annotations

from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from rm_client.com_port_config import (
    ComPortConfig,
    apply_com_port_overrides_to_config_data,
    apply_com_port_overrides_to_registry,
    load_com_port_config,
)
from rm_client.backend.video.receiver import LegacyReceiverControl, discover_receiver_port
from rm_client.backend.video.receiver_protocol import (
    CHANNEL_FREQUENCIES,
    SET_CONFIG,
    channel_payload,
    encode_receiver_command,
)
from rm_client.backend.video.udp import RmVideoBackend
from rm_client.model import build_default_registry
from rm_client.transports import AnnexBDatagramStream


def _build_status_frame(freq_key15: int, freq_key17: int) -> bytes:
    from rm_client.backend.video.receiver_protocol import HOST_ADDRESS, PUSH_STATUS, RECEIVER_ADDRESS, _crc

    entries = [
        (10, 0),
        (15, freq_key15),
        (6, 4),
        (7, 9836),
        (17, freq_key17),
        (11, 0),
        (12, 60),
        (13, 34),
    ]
    payload = bytearray()
    for k, v in entries:
        payload.extend(struct.pack("<BH", k, v))
    while len(payload) < 54:
        payload.extend(struct.pack("<BH", 0xFF, 0))
    header = bytearray(struct.pack("<BH", 0x55, (13 + len(payload)) | 0x0400))
    header.append(_crc(header, 0x77, 0x8C))
    header.extend(struct.pack("<BBHBBB", RECEIVER_ADDRESS, HOST_ADDRESS, 0x1234, 0, 9, PUSH_STATUS))
    header.extend(payload)
    return bytes(header) + struct.pack("<H", _crc(header, 0x3692, 0x8408))


class ComPortConfigTests(unittest.TestCase):
    def test_parses_header_macros_with_comments_and_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            hdr = Path(tmp) / "com_port_config.h"
            hdr.write_text(
                """
                /* block comment */
                #define POLAR_COM_HEADER_OVERRIDE 1
                #define POLAR_LEGACY_VIDEO_COM_PORT "COM22" // inline comment
                #define POLAR_LEGACY_VIDEO_BAUDRATE 961200u
                #define POLAR_LEGACY_VIDEO_CHANNEL 3
                #define POLAR_ANGLE_RX_COM_PORT "COM21"
                #define POLAR_ANGLE_TX_COM_PORT "COM23"
                #define POLAR_ANGLE_BAUDRATE 115200
                #define POLAR_REFEREE_SERIAL_COM_PORT "COM24"
                #define POLAR_ROBOT_LINK_COM_PORT "COM25"
                """,
                encoding="utf-8",
            )
            cfg = load_com_port_config(hdr)
        self.assertTrue(cfg.override_enabled)
        self.assertEqual(cfg.legacy_video_port, "COM22")
        self.assertEqual(cfg.legacy_video_baudrate, 961200)
        self.assertEqual(cfg.legacy_video_channel, 3)
        self.assertEqual(cfg.angle_rx_port, "COM21")
        self.assertEqual(cfg.angle_tx_port, "COM23")
        self.assertEqual(cfg.referee_serial_port, "COM24")
        self.assertEqual(cfg.robot_link_port, "COM25")

    def test_apply_overrides_updates_config_data_and_registry(self):
        cfg = ComPortConfig(
            override_enabled=True,
            legacy_video_port="COM18",
            legacy_video_channel=2,
            angle_rx_port="COM19",
            angle_tx_port="Stub",
            referee_serial_port="COM20",
            robot_link_port="Stub",
        )
        raw = {
            "modules": {
                "CameraFeed": {"settings": {"Legacy Channel": 1}},
                "ControllerAngles": {"settings": {"Angle RX Port": "COM13", "Angle TX Port": "Stub"}},
                "SerialBridge": {"settings": {"Port": "Stub"}},
                "RobotLink": {"settings": {"Port": "COM9"}},
            }
        }
        merged = apply_com_port_overrides_to_config_data(raw, cfg)
        self.assertEqual(merged["modules"]["CameraFeed"]["settings"]["Legacy Channel"], 2)
        self.assertEqual(merged["modules"]["ControllerAngles"]["settings"]["Angle RX Port"], "COM19")
        self.assertEqual(merged["modules"]["SerialBridge"]["settings"]["Port"], "COM20")
        self.assertEqual(merged["modules"]["RobotLink"]["settings"]["Port"], "Stub")
        self.assertEqual(raw["modules"]["ControllerAngles"]["settings"]["Angle RX Port"], "COM13")

        with patch("rm_client.model.polar_port_choices", return_value=["Stub"]), \
                patch("rm_client.model.dt7_port_choices", return_value=["Auto"]):
            registry = build_default_registry()
        apply_com_port_overrides_to_registry(registry, cfg)
        self.assertEqual(registry.get("ControllerAngles").get_setting("Angle RX Port").value, "COM19")
        self.assertEqual(registry.get("CameraFeed").get_setting("Legacy Channel").value, 2)

    def test_discover_receiver_port_honors_explicit_header_port(self):
        self.assertEqual(discover_receiver_port("COM15"), "COM15")


class Vt02HeaderAndRecoveryTests(unittest.TestCase):
    def test_annexb_stream_strips_8byte_vt02_header_and_preserves_raw_annexb(self):
        stream = AnnexBDatagramStream()
        nal1 = b"\x00\x00\x00\x01\x67\x64\x00\x34"
        pkt1 = b"\x47\x78\x56\x00\x00\x5a\x30\x01" + nal1
        self.assertEqual(stream.push_packet(pkt1), nal1)
        # 紧随其后的分片序号 +1（无起始码）也正确剥离 8 字节头。
        cont = b"\xaa\xbb\xcc\xdd\xee\xff"
        pkt2 = b"\x47\x79\x56\x00\x40\x5a\x30\x01" + cont
        self.assertEqual(stream.push_packet(pkt2), cont)
        # 裸 Annex-B 流（无 0x47 包头）原样透传。
        raw = b"\x00\x00\x00\x01\x61\xe0\xc8\x8f"
        self.assertEqual(stream.push_packet(raw), raw)

    def test_unset_camp_freq_key17_triggers_set_config(self):
        status_unset_k17 = _build_status_frame(CHANNEL_FREQUENCIES[1], 0xFFFF)
        status_locked = _build_status_frame(CHANNEL_FREQUENCIES[1], CHANNEL_FREQUENCIES[1])
        port = Mock(in_waiting=0)
        written = threading.Event()
        expected_cmd = encode_receiver_command(SET_CONFIG, channel_payload(1))

        def read_fn(_count):
            time.sleep(0.01)
            return status_locked if written.is_set() else status_unset_k17

        def write_fn(data):
            if data == expected_cmd:
                written.set()
            return len(data)

        port.read.side_effect = read_fn
        port.write.side_effect = write_fn
        with patch("serial.Serial", return_value=port):
            control = LegacyReceiverControl(1, port="COM15")
            try:
                control.start()
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and not control.stats()["ready"]:
                    time.sleep(0.01)
                self.assertTrue(written.is_set())
                self.assertTrue(control.stats()["ready"])
                self.assertEqual(control.stats()["port"], "COM15")
                self.assertGreaterEqual(control.stats()["configuration_writes"], 1)
            finally:
                control.stop()

    def test_poll_connection_recovers_after_legacy_receiver_error(self):
        backend = RmVideoBackend()
        backend.ingress_mode = "legacy-vt02-h264"
        backend.legacy_control_enabled = True
        backend.legacy_port = "COM15"
        backend.running = True
        failed_ctrl = Mock()
        failed_ctrl.channel = 1
        failed_ctrl._configured_port = "COM15"
        failed_ctrl._baudrate = 961200
        failed_ctrl.cleanup_complete = True
        failed_ctrl.stop_pending = False
        failed_ctrl.stats.return_value = {"state": "error", "ready": False, "close_error": ""}
        backend.legacy_control = failed_ctrl
        with patch.object(backend, "ingress_stats", return_value={
            "listening": True, "accepted_fragment_at": 0.0, "accepted_packets": 0,
        }), patch("rm_client.backend.video.udp.LegacyReceiverControl") as factory:
            backend.poll_connection()
            self.assertIs(backend.legacy_control, failed_ctrl)
            backend._legacy_retry_at = time.perf_counter() - 0.1
            backend.poll_connection()
            factory.assert_called_once_with(1, port="COM15", baudrate=961200)
            factory.return_value.start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
