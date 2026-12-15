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

/**
 * @file vts_av_playback_crypto.h
 * @brief ClearKey AES-CTR helpers for the AV playback suite: encrypt frames in the test,
 *        build the matching ClearKey JWK license, and derive per-frame IVs.
 */

#ifndef VTS_AV_PLAYBACK_CRYPTO_H
#define VTS_AV_PLAYBACK_CRYPTO_H

#include "base64.h"
#include "cipher.h"

#include <cstdint>
#include <string>
#include <vector>

namespace vts_av_playback {

using Bytes = std::vector<uint8_t>;

/** Advance by consumed AES blocks, so adjacent frames never reuse a CTR counter. */
inline Bytes frameIv(const Bytes& baseIv, uint32_t counterBlocks)
{
    Bytes iv = baseIv;
    uint64_t carry = counterBlocks;
    for (size_t i = iv.size(); i > 0 && carry != 0; --i)
    {
        carry += iv[i - 1];
        iv[i - 1] = static_cast<uint8_t>(carry & 0xff);
        carry >>= 8;
    }
    return iv;
}

/** Encrypts one frame with AES-128-CTR (whole frame is one encrypted subsample). */
inline bool encryptFrame(const Bytes& key, const Bytes& iv, const Bytes& plain, Bytes* cipher)
{
    return rdk::clearkey::aesCrypt(true, "AES/CTR/NoPadding", key, iv, plain, cipher)
            == rdk::clearkey::Err::Ok;
}

/** ClearKey JWK-set license response carrying a single key. */
inline std::string makeJwkLicense(const Bytes& keyId, const Bytes& key)
{
    return std::string("{\"keys\":[{\"kty\":\"oct\",\"kid\":\"")
            + rdk::clearkey::base64UrlEncode(keyId.data(), keyId.size())
            + "\",\"k\":\"" + rdk::clearkey::base64UrlEncode(key.data(), key.size())
            + "\"}],\"type\":\"temporary\"}";
}

}  // namespace vts_av_playback

#endif
