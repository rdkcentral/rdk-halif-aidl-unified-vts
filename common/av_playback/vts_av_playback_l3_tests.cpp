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
 * @file vts_av_playback_l3_tests.cpp
 * @brief L3 AV playback suite: ClearKey AES-CTR protect in the test, decrypt via the DRM
 *        service into an AVBuffer, and verify the bytes handed to the decoders.
 *
 * Gated by the DRM L3 enable setting (DRM_L3_ENABLE=1).
 */

#include "vts_drm.h"
#include "vts_drm_avbuffer.h"
#include "vts_drm_parse_testconfig.h"
#include "vts_av_playback_crypto.h"
#include "vts_av_playback_config.h"
#include "vts_planecontrol_playback.h"
#include "vts_audiomixer_playback.h"

#include <com/rdk/hal/drm/KeyRequest.h>
#include <com/rdk/hal/drm/KeyType.h>
#include <com/rdk/hal/drm/Mode.h>
#include <com/rdk/hal/drm/SecurityLevel.h>
#include <com/rdk/hal/drm/SubSample.h>

#include <algorithm>
#include <cerrno>
#include <climits>
#include <cstring>
#include <cstdlib>
#include <com/rdk/hal/avbuffer/HeapMetrics.h>
#include <fstream>
#include <memory>
#include <tuple>
#include <unistd.h>
#include <string>
#include <vector>

using android::sp;
using android::binder::Status;
using com::rdk::hal::drm::KeyRequest;
using com::rdk::hal::drm::KeyType;
using com::rdk::hal::drm::Mode;
using com::rdk::hal::drm::SecurityLevel;
using com::rdk::hal::drm::SubSample;
using vts_av_playback::Bytes;
using vts_drm::SampleBuffers;

namespace {

constexpr size_t kFrameCount = 8;
constexpr size_t kFrameSize = 4096;

class DecryptingSession {
public:
    ~DecryptingSession() { close(); }

    /** Opens a session and installs a ClearKey license generated for keyId/key. */
    bool open(const Bytes& keyId, const Bytes& key)
    {
        com::rdk::hal::drm::CryptoSchemes schemes;
        if (gDrmFactory == nullptr || !gDrmFactory->getSupportedCryptoSchemes(&schemes).isOk()) {
            UT_LOG_ERROR("Unable to discover DRM schemes");
            return false;
        }
        const auto clearKey = std::find_if(schemes.uuids.begin(), schemes.uuids.end(),
            [](const Uuid& uuid) { return rdk::clearkey::isSupportedUuid(uuid.uuid); });
        if (clearKey == schemes.uuids.end()) {
            UT_LOG_ERROR("The initialized DRM factory does not advertise ClearKey");
            return false;
        }
        const Uuid uuid = *clearKey;
        if (!vts_drm_createPlugins(uuid, &drm, &crypto).isOk() || drm == nullptr || crypto == nullptr) {
            UT_LOG_ERROR("Unable to create DRM and crypto plugins");
            return false;
        }
        SecurityLevel level;
        if (!vts_drm_parse_security_level(vts_drm_config_value("DRM_L3_SECURITY_LEVEL"), &level)) {
            return false;
        }
        if (!drm->openSession(level, &session).isOk() || session.empty()) {
            UT_LOG_ERROR("Unable to open DRM session");
            return false;
        }
        KeyRequest request;
        if (!drm->getKeyRequest(session, keyId, "video/webm", KeyType::STREAMING, {}, &request).isOk() ||
                request.request.empty()) {
            UT_LOG_ERROR("Unable to create a streaming key request");
            return false;
        }
        const std::string license = vts_av_playback::makeJwkLicense(keyId, key);
        com::rdk::hal::drm::KeySetId keySetId;
        if (!drm->provideKeyResponse(session, Bytes(license.begin(), license.end()), &keySetId).isOk()) {
            UT_LOG_ERROR("DRM license response was rejected");
            return false;
        }
        if (!crypto->setMediaDrmSession(session).isOk()) {
            UT_LOG_ERROR("Unable to bind the DRM session to the crypto plugin");
            return false;
        }
        return true;
    }

    bool close()
    {
        if (drm != nullptr && !session.empty()) {
            if (!drm->closeSession(session).isOk()) {
                UT_LOG_ERROR("Unable to close DRM session");
                return false;
            }
            session.clear();
        }
        return true;
    }

    sp<IDrmPlugin> drm;
    sp<ICryptoPlugin> crypto;
    Bytes session;
};

class DecryptedStream
{
public:
    ~DecryptedStream()
    {
        if (mFd >= 0 && ::close(mFd) != 0)
            UT_LOG_ERROR("Unable to close decrypted stream: %s", std::strerror(errno));
        if (!mPath.empty() && ::unlink(mPath.c_str()) != 0)
            UT_LOG_ERROR("Unable to remove decrypted stream: %s", std::strerror(errno));
    }

    const std::string& path() const { return mPath; }

    bool prepare(const std::string& input,
                 const std::vector<std::tuple<int32_t, int64_t, bool>>& frames,
                 const vts_av_playback::PlaybackConfig& config)
    {
        if (frames.empty())
        {
            UT_LOG_ERROR("Playback requires frame sizes and PTS in the existing stream configuration");
            return false;
        }
        std::ifstream source(input, std::ios::binary | std::ios::ate);
        const auto length = source.tellg();
        if (!source || length <= 0 || length > INT32_MAX)
        {
            UT_LOG_ERROR("Unable to read stream, or stream exceeds INT32_MAX bytes: %s", input.c_str());
            return false;
        }
        const size_t size = static_cast<size_t>(length);
        source.seekg(0);
        size_t covered = 0;
        size_t capacity = 0;
        for (const auto& frame : frames)
        {
            const int32_t bytes = std::get<0>(frame);
            if (bytes <= 0 || std::get<2>(frame) ||
                static_cast<size_t>(bytes) > size - covered)
            {
                UT_LOG_ERROR("Invalid frame size or error frame in playback stream: %s", input.c_str());
                return false;
            }
            covered += static_cast<size_t>(bytes);
            capacity = std::max(capacity, static_cast<size_t>(bytes));
        }
        if (covered != size)
        {
            UT_LOG_ERROR("Frame sizes must cover the complete playback stream: %s", input.c_str());
            return false;
        }
        char path[] = "/tmp/vts-av-playback-XXXXXX";
        mFd = ::mkstemp(path);
        if (mFd < 0)
        {
            UT_LOG_ERROR("Unable to create decrypted stream: %s", std::strerror(errno));
            return false;
        }
        mPath = path;
        DecryptingSession licensed;
        UT_LOG_INFO("AV playback: acquiring ClearKey license");
        if (!licensed.open(config.keyId, config.key))
            return false;
        SampleBuffers buffers;
        if (!buffers.open(capacity))
            return false;
        uint32_t counterBlocks = 0;
        size_t index = 0;
        for (const auto& frame : frames)
        {
            Bytes plain(static_cast<size_t>(std::get<0>(frame)));
            source.read(reinterpret_cast<char*>(plain.data()), static_cast<std::streamsize>(plain.size()));
            if (!source)
            {
                UT_LOG_ERROR("Unable to read playback frame %zu", index);
                return false;
            }
            const Bytes iv = vts_av_playback::frameIv(config.iv, counterBlocks);
            counterBlocks += static_cast<uint32_t>((plain.size() + 15) / 16);
            Bytes encrypted;
            if (!vts_av_playback::encryptFrame(config.key, iv, plain, &encrypted))
            {
                UT_LOG_ERROR("Unable to encrypt playback frame %zu", index);
                return false;
            }
            if (!buffers.writeSource(encrypted))
                return false;
            SubSample sub;
            sub.numBytesOfClearData = 0;
            sub.numBytesOfEncryptedData = static_cast<int32_t>(encrypted.size());
            int32_t written = 0;
            const Status status = licensed.crypto->decrypt(
                buffers.decryptArgs(config.keyId, iv, Mode::AES_CTR, {sub}), &written);
            if (!status.isOk() || written != static_cast<int32_t>(plain.size()))
            {
                UT_LOG_ERROR("Unable to decrypt playback frame %zu: %s, bytes=%d",
                             index, vts_drm_status_error_name(status), written);
                return false;
            }
            Bytes decrypted;
            if (!buffers.readDestination(&decrypted, plain.size()))
                return false;
            if (decrypted != plain)
            {
                UT_LOG_ERROR("Decrypted bytes mismatch at frame %zu; playback refused", index);
                return false;
            }
            size_t offset = 0;
            while (offset < decrypted.size())
            {
                const ssize_t count = ::write(mFd, decrypted.data() + offset, decrypted.size() - offset);
                if (count < 0 && errno == EINTR)
                    continue;
                if (count <= 0)
                {
                    UT_LOG_ERROR("Unable to write decrypted frame %zu: %s", index, std::strerror(errno));
                    return false;
                }
                offset += static_cast<size_t>(count);
            }
            ++index;
        }
        const int fd = mFd;
        mFd = -1;
        if (::close(fd) != 0)
        {
            UT_LOG_ERROR("Unable to close decrypted stream: %s", std::strerror(errno));
            return false;
        }
        const bool buffersClosed = buffers.cleanup();
        const bool sessionClosed = licensed.close();
        if (!buffersClosed || !sessionClosed)
            return false;
        UT_LOG_INFO("AV playback: encrypted, decrypted and compared %zu frames (%zu bytes)", index, size);
        return true;
    }

private:
    int mFd = -1;
    std::string mPath;
};

template <typename Result>
void validatePlayback(const Result& result)
{
    UT_LOG_INFO("AV playback: decoded=%d errors=%d drops=%d decoderEvents=%d FFR=%d EOS=%d underflows=%d",
                result.framesDecoded, result.decodeErrors, result.framesDropped, result.decoderErrors,
                result.firstFrameRendered, result.endOfStream, result.underflows);
    // Decoder metrics may be -1 when the HAL does not implement the counter.
    UT_ASSERT_TRUE(result.framesDecoded > 0 || result.framesDecoded == -1);
    UT_ASSERT_TRUE(result.decodeErrors == 0 || result.decodeErrors == -1);
    UT_ASSERT_TRUE(result.framesDropped == 0 || result.framesDropped == -1);
    UT_ASSERT_EQUAL(result.decoderErrors, 0);
    UT_ASSERT_TRUE(result.firstFrameRendered);
    UT_ASSERT_TRUE(result.endOfStream);
    UT_ASSERT_EQUAL(result.underflows, 0);
}

}  // namespace

class VTS_L3_AvPlaybackDrm : public DrmSchemeTest {
public:
    VTS_L3_AvPlaybackDrm() : DrmSchemeTest("clearkey", "L3") {}
    static bool enabled()
    {
        const char* value = vts_drm_config_value("DRM_L3_ENABLE");
        return value != nullptr && std::string(value) == "1";
    }
    void SetUp() override
    {
        // Selects the ClearKey profile and binds its factory; restored in TearDown().
        DrmSchemeTest::SetUp();
        if (IsSkipped() || HasFatalFailure())
            return;
        UT_ASSERT_NOT_EQUAL_FATAL(gDrmFactory, nullptr) << "DRM factory unavailable";
        mBufferManager = android::interface_cast<com::rdk::hal::avbuffer::IAVBuffer>(
            android::defaultServiceManager()->getService(
                android::String16(com::rdk::hal::avbuffer::IAVBuffer::serviceName().c_str())));
        UT_ASSERT_NOT_EQUAL_FATAL(mBufferManager, nullptr) << "AVBuffer service unavailable";
        const Status status = mBufferManager->getHeapMetrics(false, &mHeapBefore);
        UT_ASSERT_TRUE_FATAL(status.isOk()) << "Unable to get initial AVBuffer heap metrics";
        mHeapRecorded = true;
    }
    void TearDown() override
    {
        DrmSchemeTest::TearDown();
        if (!mHeapRecorded)
            return;
        com::rdk::hal::avbuffer::HeapMetrics after;
        const Status status = mBufferManager->getHeapMetrics(false, &after);
        UT_ASSERT_TRUE_FATAL(status.isOk()) << "Unable to get final AVBuffer heap metrics";
        UT_ASSERT_EQUAL(mHeapBefore.secure, after.secure);
        UT_ASSERT_EQUAL(mHeapBefore.bytesUsed, after.bytesUsed);
        UT_ASSERT_EQUAL(mHeapBefore.bytesTotal, after.bytesTotal);
    }
private:
    sp<com::rdk::hal::avbuffer::IAVBuffer> mBufferManager;
    com::rdk::hal::avbuffer::HeapMetrics mHeapBefore;
    bool mHeapRecorded = false;
};

/**
 * Encrypts synthetic frames in the test with ClearKey AES-CTR, decrypts each through
 * ICryptoPlugin::decrypt into an AVBuffer and checks the bytes equal the original frames.
 * This is the exact byte path later fed to the video and audio decoders.
 */
UT_ADD_TEST_TO_GROUP(VTS_L3_AvPlaybackDrm, UT_TESTS_L3)
UT_ADD_TEST(VTS_L3_AvPlaybackDrm, decryptedFramesMatchPlaintext_pos)
{
    if (!enabled()) {
        UT_LOG_INFO("DRM L3 disabled; set DRM_L3_ENABLE=1");
        UT_IGNORE_TEST();
    }

    vts_av_playback::PlaybackConfig config;
    UT_ASSERT_TRUE_FATAL(vts_av_playback::loadPlaybackConfig(&config));

    DecryptingSession licensed;
    UT_ASSERT_TRUE_FATAL(licensed.open(config.keyId, config.key));

    SampleBuffers buffers;
    UT_ASSERT_TRUE_FATAL(buffers.open(kFrameSize));

    for (size_t i = 0; i < kFrameCount; ++i) {
        Bytes plain(kFrameSize);
        for (size_t b = 0; b < plain.size(); ++b) {
            plain[b] = static_cast<uint8_t>((b * 31 + i * 7) & 0xff);
        }
        const Bytes iv = vts_av_playback::frameIv(
            config.iv, static_cast<uint32_t>(i * ((kFrameSize + 15) / 16)));
        Bytes cipher;
        UT_ASSERT_TRUE_FATAL(vts_av_playback::encryptFrame(config.key, iv, plain, &cipher));
        UT_ASSERT_TRUE(cipher != plain);

        UT_ASSERT_TRUE_FATAL(buffers.writeSource(cipher));
        SubSample sub;
        sub.numBytesOfClearData = 0;
        sub.numBytesOfEncryptedData = static_cast<int32_t>(cipher.size());
        int32_t decryptedBytes = 0;
        DRM_CRYPTO_PLUGIN_DECRYPT_SUCCESS(
                licensed.crypto, buffers.decryptArgs(config.keyId, iv, Mode::AES_CTR, {sub}), decryptedBytes);
        UT_ASSERT_EQUAL(decryptedBytes, static_cast<int32_t>(plain.size()));

        Bytes decrypted;
        UT_ASSERT_TRUE_FATAL(buffers.readDestination(&decrypted, plain.size()));
        UT_ASSERT_TRUE(decrypted == plain);
    }

    UT_ASSERT_TRUE(buffers.cleanup());
    UT_ASSERT_TRUE(licensed.close());
}

UT_ADD_TEST(VTS_L3_AvPlaybackDrm, playProtectedVideo_pos)
{
    vts_av_playback::PlaybackConfig config;
    UT_ASSERT_TRUE_FATAL(vts_av_playback::loadPlaybackConfig(&config));
    UT_ASSERT_FALSE_FATAL(config.videoStream.empty()) << "Set AV_PLAYBACK_VIDEO_STREAM";
    UT_ASSERT_FALSE_FATAL(config.videoScenario.empty());
    std::vector<std::unique_ptr<DecryptedStream>> streams;
    vts_planecontrol_playback(config.videoScenario.c_str(), config.videoStream,
        [&](videoDecoderTestConfiguration_t& decoder) {
            auto stream = std::make_unique<DecryptedStream>();
            if (!stream->prepare(decoder.input, decoder.frameDetails, config))
                return false;
            decoder.input = stream->path();
            decoder.endOfStream = true;
            decoder.decoderDelay = 0;
            decoder.stopPts = decoder.flushPts = decoder.flushResetPts = decoder.eosPts = -1;
            decoder.sink_underflow_pts = decoder.sink_discardFramesUntilPts = -1;
            streams.push_back(std::move(stream));
            UT_LOG_INFO("AV playback: starting video decoder -> video sink -> plane (existing clock path)");
            return true;
        },
        [](const PlaneControlPlaybackResult& result) { validatePlayback(result); });
}

UT_ADD_TEST(VTS_L3_AvPlaybackDrm, playProtectedAudio_pos)
{
    vts_av_playback::PlaybackConfig config;
    UT_ASSERT_TRUE_FATAL(vts_av_playback::loadPlaybackConfig(&config));
    UT_ASSERT_FALSE_FATAL(config.audioStream.empty()) << "Set AV_PLAYBACK_AUDIO_STREAM";
    UT_ASSERT_FALSE_FATAL(config.audioScenario.empty());
    UT_ASSERT_FALSE_FATAL(config.audioDecoderScenario.empty());
    std::vector<std::unique_ptr<DecryptedStream>> streams;
    vts_audiomixer_playback(config.audioScenario.c_str(), config.audioDecoderScenario.c_str(),
        config.audioStream,
        [&](testConfiguration_t& decoder) {
            auto stream = std::make_unique<DecryptedStream>();
            if (!stream->prepare(decoder.input, decoder.frameDetails, config))
                return false;
            decoder.input = stream->path();
            decoder.decoderDelay = 0;
            decoder.stopPts = decoder.flushPts = decoder.flushRestPts = decoder.eosPts = -1;
            decoder.sinkFlushPts = -1;
            decoder.sinkEosPts = std::get<1>(decoder.frameDetails.back());
            streams.push_back(std::move(stream));
            UT_LOG_INFO("AV playback: starting audio decoder -> audio sink -> mixer (existing clock path)");
            return true;
        },
        [](const AudioMixerPlaybackResult& result) { validatePlayback(result); });
}

UT_ADD_TEST(VTS_L3_AvPlaybackDrm, encryptCtrKnownVector_pos)
{
    const Bytes key = {0x2b,0x7e,0x15,0x16,0x28,0xae,0xd2,0xa6,0xab,0xf7,0x15,0x88,0x09,0xcf,0x4f,0x3c};
    const Bytes iv = {0xf0,0xf1,0xf2,0xf3,0xf4,0xf5,0xf6,0xf7,0xf8,0xf9,0xfa,0xfb,0xfc,0xfd,0xfe,0xff};
    const Bytes plain = {0x6b,0xc1,0xbe,0xe2,0x2e,0x40,0x9f,0x96,0xe9,0x3d,0x7e,0x11,0x73,0x93,0x17,0x2a};
    const Bytes expected = {0x87,0x4d,0x61,0x91,0xb6,0x20,0xe3,0x26,0x1b,0xef,0x68,0x64,0x99,0x0d,0xb6,0xce};
    Bytes encrypted;
    UT_ASSERT_TRUE_FATAL(vts_av_playback::encryptFrame(key, iv, plain, &encrypted));
    UT_ASSERT_TRUE(encrypted == expected);
    Bytes advanced = iv;
    advanced[14] = 0xff;
    advanced[15] = 0x00;
    UT_ASSERT_TRUE(vts_av_playback::frameIv(iv, 1) == advanced);
}
