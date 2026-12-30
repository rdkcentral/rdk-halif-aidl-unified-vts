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
sys.path.append(os.path.join(dir_path, "../../"))
setup_file_full_path = test_setup_path = os.path.join(dir_path, "vts_audiomixer_l3_test_setup.yaml")

from vts_helper import VTSTestHelperClass, ConfigRead
from raft.framework.core.logModule import logModule
from rdk_raft.controller import Controller

SUITE_NAME = "VTS_L3_AudioMixer"
MODULE_NAME = "audiomixer"
AUDIOMIXER_CONFIG_PATH = os.path.join(
    dir_path,
    "../../../../vts_hal_test_components/audiomixer/audiomixer_test_configuration/vts_l3_AudioMixer_test_config.yaml",
)

HDMI_INPUT_SIGNAL_STATE = "LOCKED"
COMPOSITE_SIGNAL_STATE = "STABLE"
# Outputs with no rdk_raft controller; the operator connects them
OPERATOR_OUTPUTS = {"ARC", "EARC", "SPDIF", "OPTICAL", "COMPOSITE", "BLUETOOTH"}

class AudioMixerL3TestClass(VTSTestHelperClass):
    """Runs the VTS_L3_AudioMixer suite, one C++ test case at a time, with its hardware set up."""

    def __init__(self, log: logModule = None):
        super().__init__(
            module_name=MODULE_NAME,
            test_name="L3_AudioMixer",
            qc_id="L3_AudioMixer_001",
            setup_file_name=setup_file_full_path,
            test_config_file_name=setup_file_full_path,
            log=log,
        )

        self.l3_test_config = ConfigRead(AUDIOMIXER_CONFIG_PATH, MODULE_NAME)

    def readExternalDeviceSetup(self) -> dict:
        """Reads the external_devices section of vts_audiomixer_l3_test_setup.yaml."""
        setup = ConfigRead(setup_file_full_path, MODULE_NAME).fields or {}
        devices = setup.get("external_devices") or {}
        return {
            "hdmi_input_ports": list(devices.get("hdmi_input_ports") or []),
            "composite_input_ports": list(devices.get("composite_input_ports") or []),
            "hdmi_output_port": int(devices.get("hdmi_output_port", 0)),
        }

    @staticmethod
    def _wantedPorts(entries: list, source_type: str, available: list) -> set:
        """Ports of source_type used by the entries; source_index -1 means every available port."""
        ports = set()
        for entry in entries:
            if str(entry.get("source_type", "")).upper() != source_type:
                continue
            index = int(entry.get("source_index", 0))
            ports.update(available if index == -1 else [index])
        return ports

    def parseExternalDevices(self, tc: str, l3_test_config: ConfigRead) -> dict:
        """Returns the external input and output devices the test case lists in the test config."""
        tc_cfg = (l3_test_config.fields.get("L3") or {}).get(tc)
        if tc_cfg is None:
            raise KeyError(f"Test case {tc} not found in the AudioMixer L3 test config")

        setup = self.readExternalDeviceSetup()
        inputs = tc_cfg.get("InputPorts") or []
        outputs = [str(o.get("port", "")).upper() for o in (tc_cfg.get("OutputPorts") or [])]

        hdmi_inputs = self._wantedPorts(inputs, "HDMI_INPUT", setup["hdmi_input_ports"])
        composite_inputs = self._wantedPorts(inputs, "COMPOSITE_INPUT", setup["composite_input_ports"])

        return {
            "hdmi_inputs": hdmi_inputs,
            "composite_inputs": composite_inputs,
            "outputs": outputs,
            "hdmi_output_port": setup["hdmi_output_port"],
        }

    def handleExternalConnectoins(self, tc: str, l3_test_config: ConfigRead):
        """Connects the external devices listed for the test case; ARC, eARC, S/PDIF etc. have no controller."""
        try:
            self.log.info(f"Handling external connections for test case {tc}")
            devices = self.parseExternalDevices(tc, l3_test_config)
            self.log.info(f"External devices for {tc}: {devices}")

            connected = getattr(self, "_connectedDevices", None)
            if connected is None:
                connected = self._connectedDevices = {"hdmi": set(), "composite": set(), "hdmi_output": False}

            # Disconnect inputs the previous test connected that this one does not need
            for port in sorted(connected["hdmi"] - devices["hdmi_inputs"]):
                self.hdmiInputController.connectDevice(port, False)
                connected["hdmi"].discard(port)
            for port in sorted(connected["composite"] - devices["composite_inputs"]):
                self.compositeInController.connectDevice(port, False)
                connected["composite"].discard(port)

            if devices["hdmi_inputs"] - connected["hdmi"]:
                if not self.hdmiInputController:
                    raise RuntimeError("hdmiController is not configured for the DUT")
                self.hdmiInputController.start()
                for port in sorted(devices["hdmi_inputs"] - connected["hdmi"]):
                    if not (self.hdmiInputController.connectDevice(port, True)
                            and self.hdmiInputController.setSignalStatus(port, HDMI_INPUT_SIGNAL_STATE)):
                        raise RuntimeError(f"HDMI input {port} connect failed")
                    connected["hdmi"].add(port)

            if devices["composite_inputs"] - connected["composite"]:
                if not self.compositeInController:
                    raise RuntimeError("compositeController is not configured for the DUT")
                for port in sorted(devices["composite_inputs"] - connected["composite"]):
                    if not (self.compositeInController.connectDevice(port, True)
                            and self.compositeInController.setSignalStatus(port, COMPOSITE_SIGNAL_STATE)):
                        raise RuntimeError(f"Composite input {port} connect failed")
                    connected["composite"].add(port)

            if "HDMI" in devices["outputs"] and not connected["hdmi_output"]:
                if not self.hdmiOutputController:
                    raise RuntimeError("hdmiController is not configured for the DUT")
                if not self.hdmiOutputController.setHotplugState(devices["hdmi_output_port"], True):
                    raise RuntimeError("HDMI output connect failed")
                if not self.hdmiOutputController.setHDCPStatus(devices["hdmi_output_port"], "UNAUTHENTICATED", "UNDEFINED"):
                    raise RuntimeError("Failed to set HDCP status to UNAUTHENTICATED")
                if not self.hdmiOutputController.setHDCPStatus(devices["hdmi_output_port"], "AUTHENTICATION_IN_PROGRESS", "UNDEFINED"):
                    raise RuntimeError("Failed to set HDCP status to AUTHENTICATION_IN_PROGRESS")
                if not self.hdmiOutputController.setHDCPStatus(devices["hdmi_output_port"], "AUTHENTICATED", "VERSION_2_X"):
                    raise RuntimeError("Failed to set HDCP status to AUTHENTICATED")
                connected["hdmi_output"] = True
            elif "HDMI" not in devices["outputs"] and connected["hdmi_output"]:
                self.hdmiOutputController.setHotplugState(devices["hdmi_output_port"], False)
                self.hdmiOutputController.setHDCPStatus(devices["hdmi_output_port"], "UNKNOWN", "UNDEFINED")
                connected["hdmi_output"] = False

            manual = [o for o in devices["outputs"] if o in OPERATOR_OUTPUTS]
            if manual:
                self.log.info(f"Outputs without a controller, connect manually before {tc}: {manual}")
            return True
        except Exception as e:
            self.log.error(f"Failed to handle external connections for test case {tc}: {str(e)}")
            return False

    @staticmethod
    def _dapSetFunctionSupported(profile_output: dict, set_function: str) -> bool:
        """Matches the DAP support rules from vts_audiomixer_l3_tests.cpp."""
        set_functions = None
        for processor in profile_output.get("supportedAQProcessors") or []:
            if str(processor.get("id", "")).upper() == "DOLBY_MS12_2_6":
                set_functions = processor.get("setFunctions") or {}
                break
        if set_functions is None:
            return False

        dap_feature = {
            "setSurroundDecoderEnable": ("setSurroundDecoderEnabled", "supportsSurroundDecoderEnabled"),
            "setBassEnhancer": ("setBassEnhancer", "supportsBassEnhancer"),
            "setVolumeLeveller": ("setVolumeLeveller", "supportsVolumeLeveller"),
            "setSurroundVirtualizer": ("setSurroundVirtualizer", "supportsSurroundVirtualizer"),
            "setMediaIntelligentSteering": ("setMediaIntelligentSteering", "supportsMediaIntelligentSteering"),
            "setPostGain": ("setPostGain", "supportsPostGain"),
            "setDialogueEnhancer": ("setDialogueEnhancer", "supportsDialogueEnhancer"),
            "setIntelligentEqualizerMode": ("setIntelligentEqualizerMode", "supportsIntelligentEqualizerMode"),
            "setGraphicEqualizerMode": ("setGraphicEqualizerMode", "supportsGraphicEqualizerMode"),
            "setDynamicRangeControlMode": ("setDynamicRangeControlMode", "supportsDynamicRangeControlMode"),
            "setAtmosLock": ("setAtmosLock", "supportsAtmosLock"),
            "setDownmixMode": ("setDownmixMode", "supportsDownmixMode"),
            "setVolumeModelerEnabled": ("setVolumeModelerEnabled", "supportsVolumeModelerEnabled"),
            "setCenterSpreadingEnabled": ("setCenterSpreadingEnabled", "supportsCenterSpreadingEnabled"),
            "setActiveDownmixEnabled": ("setActiveDownmixEnabled", "supportsActiveDownmixEnabled"),
        }.get(set_function)
        if dap_feature is None:
            return False

        section_name, capability_name = dap_feature
        section = set_functions.get(section_name) or {}
        return section.get(capability_name) is True

    def countApplicableMixers(self, tc_cfg: dict) -> int:
        """Counts profile mixers that can run the test case; the C++ side repeats the test for each."""

        profile_fields = getattr(self.profile_on_host, "fields", None)
        if not isinstance(profile_fields, dict):
            profile_fields = getattr(self.profile_on_host, "__dict__", {})
        resources = profile_fields.get("resources") or []
        output_ports = profile_fields.get("outputPorts") or []
        if not resources or not output_ports:
            return 0

        inputs = tc_cfg.get("InputPorts") or []
        outputs = tc_cfg.get("OutputPorts") or []
        output_types = {str(output_cfg.get("port", "")).upper() for output_cfg in outputs}
        supported_output_types = {
            str(output_cfg.get("portType", "")).upper()
            for output_cfg in output_ports
        }

        if not output_types <= supported_output_types:
            return 0

        controls = tc_cfg.get("Controls") or {}
        dap_controls = [
            control for control in (controls.get("timed_controls") or [])
            if str(control.get("action", "")).upper() == "SET_DAP"
        ]
        for dap in dap_controls:
            output_index = int(dap.get("output_index", -1))
            if output_index < 0 or output_index >= len(outputs):
                return 0
            output_type = str(outputs[output_index].get("port", "")).upper()
            profile_output = next(
                (
                    output_cfg for output_cfg in output_ports
                    if str(output_cfg.get("portType", "")).upper() == output_type
                ),
                None,
            )
            if profile_output is None:
                return 0
            if not self._dapSetFunctionSupported(profile_output, dap.get("set_function")):
                return 0

        count = 0
        for mixer in resources:
            supported_sources = {
                str(source_type).upper()
                for source_type in (mixer.get("supportedSourceTypes") or [])
            }
            mixer_inputs = mixer.get("inputs") or []
            used_input_indices = set()
            used_fixed_sources = set()
            mixer_applicable = len(inputs) <= len(mixer_inputs)

            for input_cfg in inputs:
                input_index = int(input_cfg.get("input_index", -1))
                source_type = str(input_cfg.get("source_type", "")).upper()
                source_index = int(input_cfg.get("source_index", -1))
                if (
                    input_index < 0
                    or input_index >= len(mixer_inputs)
                    or input_index in used_input_indices
                ):
                    mixer_applicable = False
                    break
                used_input_indices.add(input_index)

                if source_index >= 0:
                    source_key = (source_type, source_index)
                    if source_key in used_fixed_sources:
                        mixer_applicable = False
                        break
                    used_fixed_sources.add(source_key)

                if source_type not in supported_sources:
                    mixer_applicable = False
                    break

            if mixer_applicable:
                count += 1
        return count

    def buildPromptDictionary(self, tc: str, l3_test_config: ConfigRead) -> list[dict[str, str]]:
        """Builds answers for the external-connection and post-test quality prompts."""
        devices = self.parseExternalDevices(tc, l3_test_config)
        tc_cfg = (l3_test_config.fields.get("L3") or {}).get(tc)
        if tc_cfg is None:
            raise KeyError(f"Test case {tc} not found in the AudioMixer L3 test config")

        has_hdmi_wildcard = any(
            str(entry.get("source_type", "")).upper() == "HDMI_INPUT"
            and int(entry.get("source_index", 0)) < 0
            for entry in (tc_cfg.get("InputPorts") or [])
        )
        hdmi_runs = len(devices["hdmi_inputs"]) if has_hdmi_wildcard else 1
        run_count = self.countApplicableMixers(tc_cfg) * hdmi_runs
        if run_count == 0:
            return []
        needs_connection_prompt = bool(
            devices["hdmi_inputs"]
            or devices["composite_inputs"]
            or any(output not in {"SPEAKERS", "INTERNAL"} for output in devices["outputs"])
        )

        prompts = []
        for _ in range(run_count):
            if needs_connection_prompt:
                prompts.append({
                    "query_type": "Direct",
                    "query": "Devices connected and ready?",
                    "input": "yes",
                })
            prompts.append({
                "query_type": "Direct",
                "query": "Output OK (sound quality, volume, DAP)?",
                "input": "user_prompt",
            })
        return prompts

    def testFunction(self) -> bool:
        """Main executor filtering only L3 suites from setup and running them."""
        if not self.test_prepare_function():
            self.log.error("Test preparation failed")
            return False

        final_result = True

        # Start UT menu once
        for i, ut_menu in enumerate(self.ut_menu):
            self.log.info(f"[Instance {i}] Starting test case...")
            ut_menu.start()

        test_suites = self.test_setup.fields.get("test", {}).get("suites", {})

        for suite_key, suite in test_suites.items():
            suite_name = suite.get("name", "")
            # Filter only L3 suites
            if not suite_name.startswith("VTS_L3_"):
                continue

            test_cases = suite.get("tests")
            # If no test_cases listed in setup, default to run ALL from catalog
            if not test_cases:
                self.log.info(f"No test_cases in setup for {suite_name}; defaulting to ALL from catalog")
                test_cases = ["all"]

            # Download streams for this suite using helper (reads list directly)
            streams = suite.get("streams", [])
            if not self.download_streams_from_list(streams):
                final_result = False

            if len(test_cases) == 1 and test_cases[0] == "all":
                self.log.stepStart(f"Test Suite: {suite_name} Run all Test cases")
                result = self.run_all(suite_name, use_all_wait_time=True)
                final_result = final_result and bool(result)
                self.log.stepResult(result, f"Test Suite: {suite_name} Run all Test cases")
            else:
                for tc in test_cases:
                    if not self.handleExternalConnectoins(tc, self.l3_test_config):
                        self.log.error(f"Skipping {tc}: external connections failed")
                        final_result = False
                        continue

                    promptWithAnswers = self.buildPromptDictionary(tc, self.l3_test_config)

                    self.log.testStart(suite_name, tc)
                    self.log.stepStart(f"Test Suite: {suite_name} Test Case: {tc}")
                    result = self.runTest(suite_name, tc, use_all_wait_time=True, prompt_with_answers=promptWithAnswers)
                    final_result = final_result and bool(result)
                    self.log.stepResult(result, f"Test Suite: {suite_name} Test Case: {tc}")
                    self.log.testResult(f'{suite_name} Finished')

        return final_result


if __name__ == "__main__":
    summaryLogName = os.path.splitext(os.path.basename(__file__))[0] + "_summary"
    summaryLog = logModule("AudioMixerL3Test", level=logModule.INFO)
    test = AudioMixerL3TestClass(summaryLog)
    test.run(False)
