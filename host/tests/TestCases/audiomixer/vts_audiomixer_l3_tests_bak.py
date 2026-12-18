#!/usr/bin/env python3
#** *****************************************************************************
# *
# * If not stated otherwise in this file or this component's LICENSE file the
# * following copyright and licenses apply:
# *
# * Copyright 2025 RDK Management
# *
# * Licensed under the Apache License, Version 2.0 (the "License");
# * you may not use this file except in compliance with the License.
# * You may obtain a copy of the License at
# *
# * http://www.apache.org/licenses/LICENSE-2.0
# *
# * Unless required by applicable law or agreed to in writing, software
# * distributed under the License is distributed on an "AS IS" BASIS,
# * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# * See the License for the specific language governing permissions and
# * limitations under the License.
# *
#* *****************************************************************************

"""
RAFT driver for the AudioMixer L3 test suite (VTS_L3_AudioMixer).

The C++ gtest side performs every mixer connection, setting and output check.
This driver only prepares the external hardware the C++ side expects and answers
its console prompt:

* Requirements are derived per test from vts_l3_AudioMixer_test_config.yaml,
  mirroring the C++ checks (confirmExternalConnections and resolveHdmiInputIndices).
* HDMI inputs, composite inputs and the HDMI output are driven through rdk_raft
  controllers. Only the devices needed by the next test are connected.
* ARC, eARC, S/PDIF, optical, composite output and Bluetooth have no controller.
  The operator confirms them on the host before the test runs.
* The C++ "(yes/no)" prompt is answered over the DUT session. Each prompt is one
  C++ run, which is one applicable mixer times one HDMI run. Prompt count is
  therefore mixer_count * HDMI runs, set per suite in vts_l3_test_setup.yaml.
"""

import os
import sys
from dataclasses import dataclass
from typing import Optional

import yaml

dir_path = os.path.dirname(os.path.realpath(__file__))
sys.path.append(os.path.join(dir_path, "../"))

from host.tests.TestCases.av.vts_helper import VTSTestHelperClass
from raft.framework.core.logModule import logModule
from rdk_raft.controller import Controller

SUITE_NAME = "VTS_L3_AudioMixer"
AUDIOMIXER_CONFIG_PATH = os.path.join(
    dir_path,
    "../../../vts_hal_test_components/audiomixer/audiomixer_test_configuration/vts_l3_AudioMixer_test_config.yaml",
)

# Text the C++ confirmExternalConnections prints before its "(yes/no)" prompt.
CPP_CONNECTION_PROMPT = "Are they connected and ready?"

# Output ports that are on-board and need no external device (C++ confirmExternalConnections).
ON_BOARD_OUTPUTS = {"SPEAKERS", "INTERNAL"}
# Output ports with no rdk_raft controller. The operator confirms them on the host.
OPERATOR_OUTPUTS = {"ARC", "EARC", "SPDIF", "OPTICAL", "COMPOSITE", "BLUETOOTH"}

# Signal states passed to the controllers when a device is connected.
HDMI_INPUT_SIGNAL_STATE = "LOCKED"
COMPOSITE_SIGNAL_STATE = "STABLE"


@dataclass(frozen=True)
class TestRequirements:
    """External hardware one C++ test needs. Mirrors the C++ prompt condition."""

    hdmi_inputs: frozenset
    hdmi_wildcard: bool
    composite_inputs: frozenset
    composite_wildcard: bool
    hdmi_output: bool
    operator_outputs: frozenset

    @property
    def needs_connection_prompt(self) -> bool:
        return bool(
            self.hdmi_inputs
            or self.hdmi_wildcard
            or self.composite_inputs
            or self.composite_wildcard
            or self.hdmi_output
            or self.operator_outputs
        )

    def sort_key(self):
        """Orders tests so consecutive tests share device connections."""
        return (
            tuple(sorted(self.hdmi_inputs)),
            self.hdmi_wildcard,
            tuple(sorted(self.composite_inputs)),
            self.composite_wildcard,
            self.hdmi_output,
            tuple(sorted(self.operator_outputs)),
        )


def load_mixer_config(path: str = AUDIOMIXER_CONFIG_PATH) -> dict:
    with open(path, "r") as f:
        return yaml.safe_load(f)


def derive_requirements(test_config: dict) -> TestRequirements:
    """Builds the device requirements for one audiomixer.L3 test entry."""
    hdmi_inputs, composite_inputs = set(), set()
    hdmi_wildcard = composite_wildcard = False

    for port in test_config.get("InputPorts", []) or []:
        source_type = port.get("source_type")
        index = int(port.get("source_index", 0))
        if source_type == "HDMI_INPUT":
            if index < 0:
                hdmi_wildcard = True
            else:
                hdmi_inputs.add(index)
        elif source_type == "COMPOSITE_INPUT":
            if index < 0:
                composite_wildcard = True
            else:
                composite_inputs.add(index)

    hdmi_output = False
    operator_outputs = set()
    for port in test_config.get("OutputPorts", []) or []:
        name = str(port.get("port", "")).upper()
        if name == "HDMI":
            hdmi_output = True
        elif name in OPERATOR_OUTPUTS:
            operator_outputs.add(name)
        # ON_BOARD_OUTPUTS and unknown names need no device, matching the C++ switch.

    return TestRequirements(
        hdmi_inputs=frozenset(hdmi_inputs),
        hdmi_wildcard=hdmi_wildcard,
        composite_inputs=frozenset(composite_inputs),
        composite_wildcard=composite_wildcard,
        hdmi_output=hdmi_output,
        operator_outputs=frozenset(operator_outputs),
    )


class ExternalDeviceManager:
    """Connects only the rdk_raft-controlled devices a test needs and tracks their state."""

    def __init__(self, log, rack_config: dict, devices_cfg: dict):
        self.log = log
        dut_cfg = rack_config.get("dut", rack_config)

        self.hdmi_input_ports = list(devices_cfg.get("hdmi_input_ports", []))
        self.composite_input_ports = list(devices_cfg.get("composite_input_ports", []))
        self.hdmi_output_port = int(devices_cfg.get("hdmi_output_port", 0))

        hdmi_cfg = dut_cfg.get("hdmiController")
        composite_cfg = dut_cfg.get("compositeController")
        self.hdmi = Controller.hdmi_input(log, hdmi_cfg) if hdmi_cfg else None
        self.hdmi_out = Controller.hdmi_output(log, hdmi_cfg) if hdmi_cfg else None
        self.composite = Controller.composite_input(log, composite_cfg) if composite_cfg else None

        self.connected_hdmi = set()
        self.connected_composite = set()
        self.hdmi_output_connected = False

    @staticmethod
    def _check(ok, what: str):
        if not ok:
            raise RuntimeError(f"Controller call failed: {what}")

    def _wanted_ports(self, fixed: frozenset, wildcard: bool, configured: list, kind: str) -> set:
        ports = set(fixed)
        if wildcard:
            ports.update(configured)
        missing = ports - set(configured)
        if missing:
            raise ValueError(f"{kind} port(s) {sorted(missing)} are used by a test but not in devices config")
        return ports

    def apply(self, req: TestRequirements):
        """Makes the connected devices exactly match the requirement."""
        want_hdmi = self._wanted_ports(req.hdmi_inputs, req.hdmi_wildcard, self.hdmi_input_ports, "HDMI input")
        want_composite = self._wanted_ports(
            req.composite_inputs, req.composite_wildcard, self.composite_input_ports, "Composite input"
        )

        for port in sorted(self.connected_hdmi - want_hdmi):
            self._check(self.hdmi.connectDevice(port, False), f"HDMI input {port} disconnect")
            self.connected_hdmi.discard(port)
        for port in sorted(want_hdmi - self.connected_hdmi):
            if self.hdmi is None:
                raise RuntimeError("hdmiController is not configured for the DUT")
            self._check(self.hdmi.connectDevice(port, True), f"HDMI input {port} connect")
            self._check(self.hdmi.setSignalStatus(port, HDMI_INPUT_SIGNAL_STATE), f"HDMI input {port} signal")
            self.connected_hdmi.add(port)

        for port in sorted(self.connected_composite - want_composite):
            self._check(self.composite.connectDevice(port, False), f"Composite input {port} disconnect")
            self.connected_composite.discard(port)
        for port in sorted(want_composite - self.connected_composite):
            if self.composite is None:
                raise RuntimeError("compositeController is not configured for the DUT")
            self._check(self.composite.connectDevice(port, True), f"Composite input {port} connect")
            self._check(self.composite.setSignalStatus(port, COMPOSITE_SIGNAL_STATE), f"Composite input {port} signal")
            self.connected_composite.add(port)

        if req.hdmi_output and not self.hdmi_output_connected:
            if self.hdmi_out is None:
                raise RuntimeError("hdmiController is not configured for the DUT")
            self._check(self.hdmi_out.setHotplugState(self.hdmi_output_port, True), "HDMI output connect")
            self.hdmi_output_connected = True
        elif not req.hdmi_output and self.hdmi_output_connected:
            self._check(self.hdmi_out.setHotplugState(self.hdmi_output_port, False), "HDMI output disconnect")
            self.hdmi_output_connected = False

    def hdmi_run_count(self, req: TestRequirements) -> int:
        """Number of HDMI runs the C++ side makes: all connected inputs for a wildcard, else one."""
        if req.hdmi_wildcard:
            return len(self.hdmi_input_ports)
        return 1

    def release(self):
        """Disconnects everything this manager connected."""
        for port in sorted(self.connected_hdmi):
            self.hdmi.connectDevice(port, False)
        for port in sorted(self.connected_composite):
            self.composite.connectDevice(port, False)
        if self.hdmi_output_connected:
            self.hdmi_out.setHotplugState(self.hdmi_output_port, False)
        self.connected_hdmi.clear()
        self.connected_composite.clear()
        self.hdmi_output_connected = False


class AudioMixerL3TestClass(VTSTestHelperClass):
    """Runs the VTS_L3_AudioMixer suite, one C++ test case at a time, with its hardware set up."""

    def __init__(self, log: logModule = None):
        super().__init__(
            module_name="VTS",
            test_name="L3_AudioMixer",
            qc_id="L3_AudioMixer_001",
            setup_file_name="vts_l3_test_setup.yaml",
            test_config_file_name="vts_l3_test_setup.yaml",
            log=log,
        )
        self.devices: Optional[ExternalDeviceManager] = None
        self.operator_answers = {}

    def _operator_confirmed(self, outputs: frozenset) -> bool:
        """Asks the operator once per distinct set of non-automatable outputs."""
        if not outputs:
            return True
        if outputs not in self.operator_answers:
            query = (
                "AudioMixer L3 needs these outputs connected: "
                + ", ".join(sorted(outputs))
                + ". Are they connected and ready? (y/n): "
            )
            self.operator_answers[outputs] = bool(self.testUserResponse.getUserYN(query))
        return self.operator_answers[outputs]

    def _select_cases(self, suite: dict, l3_tests: dict) -> list:
        requested = suite.get("tests") or []
        if not requested or requested == ["all"]:
            names = list(l3_tests.keys())
        else:
            missing = [t for t in requested if t not in l3_tests]
            if missing:
                raise ValueError(f"Tests not defined in AudioMixer L3 config: {missing}")
            names = requested
        return [(name, derive_requirements(l3_tests[name])) for name in names]

    def _build_prompts(self, req: TestRequirements, mixer_count: int) -> Optional[list]:
        """One answer per expected C++ connection prompt, or None when no prompt is expected."""
        if not req.needs_connection_prompt:
            return None
        runs = mixer_count * self.devices.hdmi_run_count(req)
        return [{"query": CPP_CONNECTION_PROMPT, "input": "y"}] * runs

    def _run_suite(self, suite: dict, l3_tests: dict) -> bool:
        final_result = True

        streams = suite.get("streams", [])
        if not self.download_streams_from_list(streams):
            final_result = False

        devices_cfg = suite.get("devices", {}) or {}
        mixer_count = int(devices_cfg.get("mixer_count", 1))
        self.devices = ExternalDeviceManager(self.log, self.dut.rawConfig, devices_cfg)

        cases = sorted(self._select_cases(suite, l3_tests), key=lambda c: c[1].sort_key())
        for name, req in cases:
            self.log.testStart(SUITE_NAME, name)
            self.log.stepStart(f"Test Suite: {SUITE_NAME} Test Case: {name}")

            if not self._operator_confirmed(req.operator_outputs):
                self.log.info(f"[{name}] Operator reported outputs not connected; skipping")
                result = "SKIPPED"
            else:
                try:
                    self.devices.apply(req)
                except (RuntimeError, ValueError) as e:
                    self.log.error(f"[{name}] Device setup failed: {e}")
                    result = False
                else:
                    prompts = self._build_prompts(req, mixer_count)
                    result = self.runTest(SUITE_NAME, name, use_all_wait_time=True, prompt_with_answers=prompts)

            final_result = final_result and bool(result)
            self.log.stepResult(result, f"Test Suite: {SUITE_NAME} Test Case: {name}")
            self.log.testResult(f"{SUITE_NAME} Finished")

        self.test_clean_all_assets()
        return final_result

    def testFunction(self) -> bool:
        if not self.test_prepare_function():
            self.log.error("Test preparation failed")
            return False

        suites = self.test_setup.fields.get("test", {}).get("suites", {})
        suite = next((s for s in suites.values() if s.get("name") == SUITE_NAME), None)
        if suite is None:
            self.log.error(f"Suite {SUITE_NAME} not found in setup file")
            return False

        l3_tests = load_mixer_config().get("audiomixer", {}).get("L3", {})

        for i, ut_menu in enumerate(self.ut_menu):
            self.log.info(f"[Instance {i}] Starting test case...")
            ut_menu.start()

        try:
            final_result = self._run_suite(suite, l3_tests)
        finally:
            if self.devices is not None:
                self.devices.release()
            for i, ut_menu in enumerate(self.ut_menu):
                self.log.info(f"[Instance {i}] Stopping test case...")
                ut_menu.stop()
            self.test_cleanup()

        return final_result


if __name__ == "__main__":
    summaryLogName = os.path.splitext(os.path.basename(__file__))[0] + "_summary"
    summaryLog = logModule("AudioMixerL3Test", level=logModule.INFO)
    test = AudioMixerL3TestClass(summaryLog)
    test.run(False)
