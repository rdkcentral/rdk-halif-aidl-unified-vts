/**
 *  If not stated otherwise in this file or this component's LICENSE
 *  file the following copyright and licenses apply:
 *
 *  Copyright 2026 RDK Management
 *
 *  Licensed under the Apache License, Version 2.0 (the License);
 *  you may not use this file except in compliance with the License.
 *  You may obtain a copy of the License at
 *
 *  http://www.apache.org/licenses/LICENSE-2.0
 *
 *  Unless required by applicable law or agreed to in writing, software
 *  distributed under the License is distributed on an AS IS BASIS,
 *  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 *  See the License for the specific language governing permissions and
 *  limitations under the License.
 */
#ifndef VTS_AV_PLAYBACK_CONFIG_H
#define VTS_AV_PLAYBACK_CONFIG_H

#include "vts_av_playback_crypto.h"

#define AV_PLAYBACK_TEST_CONFIG_PATH "./av_playback_test_configuration/vts_l3_av_playback_test_config.yaml"

namespace vts_av_playback {

struct PlaybackConfig
{
    Bytes keyId;
    Bytes key;
    Bytes iv;
    std::string videoScenario;
    std::string videoStream;
    std::string audioScenario;
    std::string audioDecoderScenario;
    std::string audioStream;
};

bool loadPlaybackConfig(PlaybackConfig* config);

} // namespace vts_av_playback
#endif
