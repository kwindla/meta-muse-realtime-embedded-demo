# Muse Watch timing measurements

December 16, 2026. These are small samples on one Mac and one paired Watch. Durations are milliseconds unless noted. Neither an audio packet nor a player enqueue measures the first audible sound at the listener's ear.

## Direct Meta API

[The direct test](tests/measure_muse.py) used one WebSocket for all six turns, with manual endpointing and hosted Responses delegation enabled. Session setup took 1,104 ms once. All six replies were direct. The input was the same 3.519-second synthetic clip including a 200 ms quiet tail. Paced trials sent 100 ms blocks in real time. Batch trials retained the clip until the end of that quiet tail. No Watch, tunnel, Pipecat worker, output buffer or speaker was in this path.

| Mode | Speech end to commit | Commit to transcript and response request | Request to audio | Speech end to audio |
|---|---:|---:|---:|---:|
| Batch | 428 | 1,118 | 946 | 2,491 |
| Paced | 202 | 279 | 560 | 1,041 |
| Paced | 201 | 206 | 687 | 1,093 |
| Batch | 461 | 894 | 860 | 2,214 |
| Batch | 497 | 927 | 726 | 2,150 |
| Paced | 202 | 217 | 686 | 1,105 |

Paced delivery saved 1,121 ms between the sample medians. The commit-to-transcript interval dropped from a median 927 to 217 ms. Both modes waited for Meta to acknowledge speech before committing. Repeated questions on one session and three trials per condition limit generalization. The synthetic clip is independent of the spoken Watch questions.

## Watch simulator and real Meta

Each run repeated the same synthetic counting request three times in one Muse session over loopback HTTPS. The Watch simulator ran the detector and encoded the audio. Both runs produced three direct answers with no simulated playback underruns. The table gives means from estimated speech end for the last two columns.

| Input | Watch endpoint | Mac acceptance to commit | Commit to request | Request to first Meta audio | Watch first audio | First enqueue |
|---|---:|---:|---:|---:|---:|---:|
| Completed turn | 399 | 308 | 580 | 738 | 2,036 | 2,161 |
| Live | 397 | 1 | 313 | 773 | 1,493 | 1,622 |

Live mode sent the first audio to Meta about 2,008 ms before acceptance. Meta acknowledged speech before the Watch finished all three turns. This removed the post-endpoint wait for speech start. The time to first audio fell by 543 ms on average. The simulator excludes the Watch radio and ngrok.

## Physical Watch, completed turns with live microphone and Meta

One session opened in 1,016 ms during listening. Four turns each issued one commit and one response request. The user ended the conversation after four playback acknowledgments. No playback queue underruns were reported. All four responses were direct.

| Turn | Watch endpoint | Mac acceptance to commit | Commit to response request | Request to first Meta audio | Remaining time | Watch first audio | First enqueue |
|---|---:|---:|---:|---:|---:|---:|---:|
| 1 | 487 | 349 | 650 | 624 | 914 | 3,025 | 3,171 |
| 2 | 562 | 393 | 1,376 | 722 | 758 | 3,813 | 3,956 |
| 3 | 556 | 460 | 352 | 587 | 784 | 2,739 | 2,875 |
| 4 | 568 | 224 | 308 | 766 | 665 | 2,532 | 2,674 |

The last two columns start at estimated speech end. Remaining time includes the final upload and decode, Mac packetization, network, relay and Watch scheduling. It cannot isolate any one network hop. Playback waits 120 ms after the first audio packet to absorb jitter. Rounding can change sums by a millisecond.

## Can the Watch send audio progressively?

A separate three-turn physical Watch test used a synthetic question and no microphone. Each encrypted POST delivered 22 records to the Mac through ngrok. The first-to-last record spans were 1,821, 1,811 and 1,801 ms. Maximum inter-record gaps were 245, 244 and 249 ms. The Mac received the end of the request 12, 24 and 15 ms after the last audio record. The observations show progressive delivery, with variable pacing. They do not establish reliability over other radio routes. The Mac could only decrypt the records after receiving the authenticated final message.

## Playback investigation

A loopback trial had continuous incoming Muse audio and 8–12 ms of overhead per audio pull. Replaying the same timing with synthetic PCM produced three gaps when each partial 400 ms packet waited for its successor. Forwarding each delta immediately produced zero. In a separate physical Watch trial an already available packet took 595 ms to retrieve and the player queue was empty for 228 ms. The streaming response removes the per-packet request. The Mac now uses 400 ms only as a maximum.

On the earlier instrumented Watch run, the first response was direct. Turns two and three invoked hosted delegation for 2.32 and 22.72 seconds. The latter produced a 20.27-second wait between acknowledgment and follow-up, and 144 ms of the acknowledgment had remained in the packetizer. A long delegated operation can still produce a natural pause. The third turn had no final playback receipt. Those questions differed from the four-turn run above, so the two runs do not measure a controlled speedup.

## Physical Watch with live input and PCM playback

All five turns used one Muse session and received direct answers. The Watch confirmed five playbacks before the user tapped End. Meta received the first append 1.03 to 2.02 seconds before the Mac accepted each turn. Acceptance to commit averaged 1.4 ms.

| Turn | Watch endpoint | Acceptance to commit | Commit to request | Request to first Meta audio | Remaining time | Watch first audio | First enqueue | Queue empty |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 511 | 1.6 | 391 | 1,019 | 799 | 2,722 | 2,861 | 0 |
| 2 | 475 | 1.1 | 237 | 579 | 299 | 1,591 | 1,737 | 597 |
| 3 | 531 | 0.9 | 196 | 544 | 235 | 1,506 | 1,655 | 0 |
| 4 | 472 | 1.6 | 221 | 559 | 196 | 1,449 | 1,579 | 0 |
| 5 | 530 | 2.0 | 199 | 527 | 315 | 1,573 | 1,716 | 734 |

Mean time to first audio was 1,768 ms, median 1,573 ms. Mean time to first enqueue was 1,910 ms. These live questions differed from the completed-turn trial. The Watch measured both gaps within a single streaming HTTPS response per turn.

| Turn and record indices | Interval between Mac writes | Interval between authenticated Watch records | Extra downstream delay |
|---|---:|---:|---:|
| 2, 0 → 1 | 150 | 1,100 | 950 |
| 5, 2 → 3 | 472 | 1,630 | 1,158 |

Intervals measured within each device avoid any need for synchronized clocks. The extra delay arose after handing the audio to the Mac HTTP stack and before the Watch finished receiving, decrypting and parsing the record. The trace cannot separate relay buffering, radio scheduling and Watch networking. A 120 ms startup cushion cannot absorb a one-second stall.

## Opus playback checks

The Mac encodes Muse's 24 kHz PCM16 using 20 ms Opus frames at 32 kbps. A synthetic speech clip passed through the Mac encoder and the Watch's Swift decoder on the Mac. The decoder returned all 184,448 samples after trimming lookahead and padding. The audio payload shrank by a factor of 11.98 before transport overhead. Opus is lossy.

The Watch simulator repeated the counting prompt three times against real Muse with live input and Opus playback. Time to first audio was 1,419, 1,407 and 1,179 ms. First enqueue averaged 1,461 ms. All three answers were direct, with no simulated underruns. The loopback trials do not reproduce stalls on the physical Watch link.

## Physical Watch with live input and Opus playback

Three microphone turns on one session returned first audio at 1,817, 1,563 and 1,611 ms after estimated speech end. The first two answers were direct and played without queue underruns. Turn three used hosted delegation. The queue was empty for 8,514 ms between acknowledgment and follow-up while the Mac sent waiting records. The follow-up had two additional empty intervals of 4 and 92 ms. All three turns had playback receipts. The next listening window timed out.

## EchoEar ESP32-S3 with real Muse

A USB-loaded system voice replaced microphone samples in the EchoEar firmware. WebRTC carried two copies of the same spoken question to Pipecat, which used Muse native turn detection and hosted Responses delegation. Both trials produced two direct replies.

| Trial | First stop to PCM | Second stop to PCM | RTP packets at Mac | Packets decoded on board | Control pongs |
|---|---:|---:|---:|---:|---:|
| 1 | 463 | 426 | 796 | 769 | 33 |
| 2 | 417 | 381 | 796 | 769 | 33 |

These intervals start when Pipecat announces the Muse turn stop and end at the first output PCM frame. They exclude native endpointing, return transport and speaker latency. They cannot be compared directly with the Watch's estimates from speech end. The second trial recorded 369 non-quiet decode frames, no decode errors and no I2S underflows. Packet counts describe opposite directions. The test does not measure microphone acoustics, barge-in or echo cancellation.
