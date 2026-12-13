# ClearKey AV Playback L3 Tests

Source: [vts_av_playback_l3_tests.cpp](./vts_av_playback_l3_tests.cpp)

The suite (`VTS_L3_AvPlaybackDrm`) acts as a VTS client of the DRM, AVBuffer and
decoder/sink HAL AIDL interfaces. It is gated by `DRM_L3_ENABLE=1`.

## Sequence diagram (`playProtectedVideo_pos` / `playProtectedAudio_pos`)

```mermaid
sequenceDiagram
    autonumber
    participant T as VTS_L3_AvPlaybackDrm (test client)
    participant F as IDrmFactory (gDrmFactory)
    participant D as IDrmPlugin (ClearKey)
    participant C as ICryptoPlugin (ClearKey)
    participant B as IAVBuffer service
    participant P as Planecontrol / AudioMixer playback
    participant DEC as Video/Audio Decoder -> Sink

    Note over T: SetUp (needs DRM_L3_ENABLE=1)
    T->>B: getService(IAVBuffer), getHeapMetrics() = heapBefore

    T->>P: vts_planecontrol_playback() / vts_audiomixer_playback()
    P-->>T: callback: decoder config (input file, frameDetails)

    rect rgb(235,245,255)
    Note over T: DecryptedStream::prepare() - DRM/ClearKey part
    T->>F: getSupportedCryptoSchemes()
    F-->>T: UUID list (must include ClearKey UUID)
    T->>F: vts_drm_createPlugins(uuid)
    F-->>T: IDrmPlugin + ICryptoPlugin
    T->>D: openSession(SecurityLevel from DRM_L3_SECURITY_LEVEL)
    D-->>T: sessionId
    T->>D: getKeyRequest(session, keyId, "video/webm", STREAMING)
    D-->>T: KeyRequest (ClearKey request)
    Note over T: makeJwkLicense(keyId, key) acts as the license server
    T->>D: provideKeyResponse(session, JWK license)
    D-->>T: KeySetId (key loaded in session)
    T->>C: setMediaDrmSession(session)
    T->>B: SampleBuffers.open(): source and destination AVBuffers
    end

    loop for each frame in frameDetails
        Note over T: frameIv(), encryptFrame() with AES-CTR (OpenSSL) gives ciphertext
        T->>B: writeSource(ciphertext)
        T->>C: decrypt(src/dst AVBuffer, keyId, iv, Mode::AES_CTR, SubSample{clear=0, enc=N})
        C->>B: read source, decrypt with session key, write destination
        C-->>T: bytesWritten
        T->>B: readDestination()
        Note over T: compare decrypted vs original plaintext, append to temp file /tmp/vts-av-playback-XXXXXX
    end

    T->>B: buffers.cleanup() (free DRM source/destination AVBuffers)
    T->>D: closeSession(session)
    Note over T: Decrypt phase is finished (once per stream, before the decoder starts).<br/>decoder.input = temp file holding the plaintext stream

    rect rgb(240,255,240)
    Note over P,DEC: Playback phase - plaintext only, DRM buffers are no longer involved
    P->>DEC: videoDecoderTest::startDecoding() / audio equivalent
    loop for each frame (offset, size, PTS) of the temp file
        DEC->>B: alloc frame in the decoder's own video/audio pool AVBuffer
        DEC->>B: map and memcpy the plaintext frame into that pool buffer
        DEC->>DEC: queue buffer to decoder -> sink -> plane / mixer
    end
    DEC-->>P: result (decoded, errors, drops, FFR, EOS, underflows)
    end
    P-->>T: validatePlayback(result) asserts decoded>0, errors=0, FFR, EOS, underflows=0

    Note over T: TearDown
    T->>B: getHeapMetrics() and assert equal to heapBefore (no leak)
```

## Flow diagram (overview)

```mermaid
flowchart LR
    A[Stream file from YAML] --> B[Split into frames via frameDetails]
    B --> C[Encrypt frame: AES-CTR in test]
    C --> D[Source AVBuffer]
    D --> E[ICryptoPlugin::decrypt]
    E --> F[Destination AVBuffer]
    F --> G{Equals original?}
    G -- no --> X[Fail, playback refused]
    G -- yes --> H[Append to temp file]
    H -->|all frames done| I[Free DRM buffers, close session]
    I --> J[Decoder reads temp file into its own pool AVBuffer]
    J --> K[Decoder -> Sink -> Plane / Mixer]
    K --> L[validatePlayback + heap leak check]
```

Known limitation: the decoder consumes plaintext from a temp file and does not receive the DRM output buffer directly.

## AIDL interfaces used

| Interface | Calls | Purpose |
|---|---|---|
| `IDrmFactory` | `getSupportedCryptoSchemes`, `createPlugins` | Find ClearKey and create the plugins |
| `IDrmPlugin` | `openSession`, `getKeyRequest`, `provideKeyResponse`, `closeSession` | ClearKey session and license handling |
| `ICryptoPlugin` | `setMediaDrmSession`, `decrypt` | AES-CTR decrypt into an AVBuffer |
| `IAVBuffer` | `getService`, `getHeapMetrics`, source/destination buffers | Buffers and leak check |
| Decoder, sink, plane, mixer HALs | Driven by the reused playback helpers | Play the decrypted stream |

## Notes

- No license server: the test builds the JWK license with `makeJwkLicense(keyId, key)`.
- Frames are encrypted in the test (OpenSSL) but decrypted only through `ICryptoPlugin::decrypt`, then compared with the original bytes.
- The decrypted bytes go to a temp file that feeds the existing decoder -> sink -> plane/mixer path.
- Encrypt/decrypt happens once per stream, before the decoder starts. The DRM source/destination AVBuffers are freed first; the decoder then copies each plaintext frame into its own pool AVBuffer. The decoder never receives encrypted data or the DRM buffers, so this is a decrypt-then-play check, not a protected-buffer decoder path.
- `decryptedFramesMatchPlaintext_pos` runs the DRM/decrypt part alone with synthetic frames; `encryptCtrKnownVector_pos` checks the AES-CTR helper against a known vector.
