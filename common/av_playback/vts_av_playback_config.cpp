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
#include "vts_av_playback_config.h"
#include <ut_kvp.h>
#include <ut_log.h>
#include <cstdlib>
#include <memory>

namespace vts_av_playback {
namespace {

bool readField(ut_kvp_instance_t* instance, const char* name, const char* variable,
               std::string* value)
{
    if (const char* overrideValue = std::getenv(variable))
    {
        *value = overrideValue;
        return true;
    }
    char buffer[UT_KVP_MAX_ELEMENT_SIZE] = {};
    const std::string path = std::string("av_playback.") + name;
    if (ut_kvp_getStringField(instance, path.c_str(), buffer, sizeof(buffer)) !=
        UT_KVP_STATUS_SUCCESS || buffer[sizeof(buffer) - 1] != '\0')
    {
        UT_LOG_ERROR("Missing or invalid AV playback field: %s", path.c_str());
        return false;
    }
    *value = buffer;
    return true;
}

bool readHex(ut_kvp_instance_t* instance, const char* name, const char* variable, Bytes* bytes)
{
    std::string hex;
    if (!readField(instance, name, variable, &hex))
        return false;
    if (hex.size() != 32)
    {
        UT_LOG_ERROR("%s must contain exactly 32 hexadecimal digits", variable);
        return false;
    }
    const auto nibble = [](char c) -> int {
        if (c >= '0' && c <= '9') return c - '0';
        if (c >= 'a' && c <= 'f') return c - 'a' + 10;
        if (c >= 'A' && c <= 'F') return c - 'A' + 10;
        return -1;
    };
    bytes->clear();
    for (size_t i = 0; i < hex.size(); i += 2)
    {
        const int high = nibble(hex[i]);
        const int low = nibble(hex[i + 1]);
        if (high < 0 || low < 0)
        {
            UT_LOG_ERROR("%s contains a non-hexadecimal digit", variable);
            return false;
        }
        bytes->push_back(static_cast<uint8_t>((high << 4) | low));
    }
    return true;
}

} // namespace

bool loadPlaybackConfig(PlaybackConfig* config)
{
    const char* path = std::getenv("AV_PLAYBACK_CONFIG");
    if (path == nullptr)
        path = AV_PLAYBACK_TEST_CONFIG_PATH;
    std::unique_ptr<ut_kvp_instance_t, decltype(&ut_kvp_destroyInstance)> instance(
        ut_kvp_createInstance(), ut_kvp_destroyInstance);
    if (!instance || ut_kvp_open(instance.get(), path) != UT_KVP_STATUS_SUCCESS)
    {
        UT_LOG_ERROR("Unable to open AV playback configuration: %s", path);
        return false;
    }
    std::string scheme;
    std::string mode;
    if (!readField(instance.get(), "scheme", "AV_PLAYBACK_SCHEME", &scheme) ||
        !readField(instance.get(), "mode", "AV_PLAYBACK_MODE", &mode))
        return false;
    if (scheme != "clearkey" || mode != "AES_CTR")
    {
        UT_LOG_ERROR("AV playback supports only clearkey with AES_CTR");
        return false;
    }
    return readHex(instance.get(), "kid_hex", "AV_PLAYBACK_KID_HEX", &config->keyId) &&
        readHex(instance.get(), "key_hex", "AV_PLAYBACK_KEY_HEX", &config->key) &&
        readHex(instance.get(), "iv_hex", "AV_PLAYBACK_IV_HEX", &config->iv) &&
        readField(instance.get(), "video_scenario", "AV_PLAYBACK_VIDEO_SCENARIO", &config->videoScenario) &&
        readField(instance.get(), "video_stream", "AV_PLAYBACK_VIDEO_STREAM", &config->videoStream) &&
        readField(instance.get(), "audio_scenario", "AV_PLAYBACK_AUDIO_SCENARIO", &config->audioScenario) &&
        readField(instance.get(), "audio_decoder_scenario", "AV_PLAYBACK_AUDIO_DECODER_SCENARIO",
                  &config->audioDecoderScenario) &&
        readField(instance.get(), "audio_stream", "AV_PLAYBACK_AUDIO_STREAM", &config->audioStream);
}

} // namespace vts_av_playback
