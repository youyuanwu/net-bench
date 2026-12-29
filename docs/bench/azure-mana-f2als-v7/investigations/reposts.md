# Independent read-ring repost counters on Azure MANA

2026-12-27 UTC | [Design](../../../read-ring.md) | [Previous guards](../archive/2026-12-29/matched.md#sender-guard-experiment) | [Environment](../archive/2026-12-29/README.md#test-environment)

**Keep this experimental.** Returning notification slots independently of
payload bytes avoided observed workload receiver-not-ready (RNR) events.
At 64 B/depth 256 the selected windows reached 97.3% of original native
throughput and 110.3% of original libfabric throughput. At depth 32 they
reached only 87.7% and 83.9%. Neither passed the 95% target at every load.
The [early feedback follow-up](#early-feedback-experiment) recovered
shallow-depth throughput without further increasing the queue sizes.

## Fresh confirmations

Two busy-poll workers and two connections per endpoint, unpaced echo,
one second of warmup and three measured seconds. Depth is per connection.
Each pair shows **original / counter**. The original sender has no
record-count guard. The counter uses 128 advertised slots for native RDMA
and 256 for libfabric, selected separately during discovery. The local
send pipeline stayed at 43. Rates are echoes/s at 64 B and one-direction
payload Gbit/s at 64 KiB. Changes compare unrounded medians. CPU is client
time at the achieved rate, not cost at a fixed offered load.

| Transport | Bytes / depth | Pairs | Rate | Change | p99 us | CPU us/echo |
|---|---:|---:|---:|---:|---:|---:|
| Native | 64 / 256 | 4 | 252,608.0 / 245,713.3 | -2.7% | 388 / 698.5 | 7.351 / 7.554 |
| Libfabric | 64 / 256 | 4 | 233,513.3 / 257,568.0 | +10.3% | 1,953 / 2,309 | 8.552 / 7.766 |
| Native | 64 / 32 | 2 | 186,419.3 / 163,558.3 | -12.3% | 391 / 660 | 10.066 / 11.835 |
| Libfabric | 64 / 32 | 2 | 198,286.5 / 166,411.0 | -16.1% | 587.5 / 672 | 10.088 / 11.993 |
| Native | 65,536 / 4 | 2 | 3.438 / 3.942 | +14.7% | 1,287 / 1,155 | 286.252 / 257.279 |
| Libfabric | 65,536 / 4 | 2 | 2.146 / 2.034 | -5.2% | 1,199 / 1,275 | 488.759 / 514.550 |

The original native depth-256 rate ranged from 207,571 to 313,894/s;
the prototype ranged from 241,347 to 248,448/s and won two of four pairs.
Libfabric won three of four. Both prototypes had higher median p99 at
depth 256 despite much smaller maxima: 657,407 to 2,639 us for native,
650,239 to 4,535 us for libfabric. The controls experienced retries.
These are not peak rates or evidence of a consistent speedup.

## Discovery

The [head-only guard](../archive/2026-12-29/matched.md#sender-guard-experiment) refreshed on
record pressure, not at half the window. The counter instead charged each
successful data or padding WRITE until the receiver reposted its slot.
One eight-byte READ sampled the byte head and cumulative repost count
independently. The prototype retained byte low-water and local send-queue
refreshes and requested feedback on notification shortage.

| Transport | Policy / advertised slots | 64 B depth 256 echoes/s | 64 B depth 32 echoes/s | 64 KiB depth 4 Gbit/s |
|---|---|---:|---:|---:|
| Native | Original | 247,623.3 | 196,634.0 | 3.810 |
| Native | Head only / 43 | 177,115.8 | 129,607.2 | 3.062 |
| Native | Counter / 43 | 213,846.7 | 124,190.0 | 3.620 |
| Native | Counter / 64 | 234,375.8 | 142,707.0 | 3.196 |
| Native | Counter / 128 | 245,717.0 | 175,631.3 | 3.388 |
| Native | Counter / 256 | 244,395.8 | 173,870.3 | 3.214 |
| Libfabric | Original | 218,347.0 | 195,837.5 | 1.909 |
| Libfabric | Head only / 43 | 135,290.0 | 82,218.2 | 2.086 |
| Libfabric | Counter / 43 | 184,243.2 | 99,007.3 | 2.006 |
| Libfabric | Counter / 64 | 249,858.7 | 120,427.8 | 1.854 |
| Libfabric | Counter / 128 | 276,557.0 | 160,495.0 | 2.178 |
| Libfabric | Counter / 256 | 278,853.8 | 183,625.7 | 1.917 |

Each policy ran four times at depth 256 and twice at each other load.
For each transport prefer windows with no client workload RNRs, requester
timeouts on either host or measured reply gaps of at least 100 ms. All
four windows qualified. Select the window maximizing the **lowest** ratio
to the original median across the three loads, breaking ties toward
smaller windows. The winning minima were 88.9% native and 93.8% libfabric.
Discovery samples do not enter the confirmation medians.

### Where writers waited

The discovery probes attributed elapsed time from a blocked write attempt
to the next observed change in blocking reason or unblocked admission.
This includes scheduling delay, not just device time. Multiple reasons
can overlap. Values below are median notification-blocked milliseconds
per client connection across warmup, measurement and drain. An unfinished
interval at teardown is excluded.

| Transport / depth at 64 B | 43 slots | 64 slots | 128 slots | 256 slots |
|---|---:|---:|---:|---:|
| Native / 256 | 3,376 | 430 | 0 | 0 |
| Libfabric / 256 | 2,888 | 198 | 10 | 1 |
| Native / 32 | 1,885 | 1,377 | 825 | 447 |
| Libfabric / 32 | 1,295 | 1,157 | 717 | 410 |

At depth 256 the selected clients issued about 24.4 feedback READs per
1,000 WRITEs. The local send guard already triggers a refresh roughly
every 41 WRITEs. At depth 32 that guard rarely fired. The selected native
client issued 7.9 READs per 1,000 WRITEs and libfabric 3.9, close to one
per full notification window. Reply completion does not itself refresh
the sender's cached count. This points to testing an earlier READ based
on **remaining notification slots**, not unread bytes. At 64 KiB the
probes instead reported byte pressure and no notification blocking.

## Validation and limits

- All 128 runs completed with 60,058,540 measured echoes, zero reported
  request errors, nonzero counts on both connections and clean server
  lifecycle events. No excluded points, failed attempts or replacements.
- In the 64 counter discovery runs there were no observed per-connection
  reply gaps of at least 100 ms, including warmup and drain. All 11 observed
  gaps were in the original libfabric depth-256 runs. The 32 confirmations
  removed hot-path probes, so their maxima cover only measured requests.
  Before each confirmation, both connections echoed and verified 131,089
  patterned bytes each, outside warmup and timing.
- The client sampled counters after setup and a 75 ms settling delay.
  Across all 80 counter runs the client saw 12 setup RNRs, all on libfabric,
  and no RNRs or requester timeouts from that snapshot through teardown.
  Server counters cover the full run and recorded 12 RNRs and no timeouts
  for these arms. The original controls saw 128 client workload RNRs,
  17 client requester timeouts and two server requester timeouts. These
  are port-wide counts, not per-operation diagnoses.
- No new retry exhaustion, fatal errors, kernel warnings or residual RDMA
  resources. Both hosts retained boot IDs, taint (server 0, client 512)
  and installed hashes. All temporary remote executables were removed.
- A native 128-slot window needs 130 receive entries including FIN and
  setup, reducing the 1,024-entry shared busy CQ limit from 22 to seven
  connections. The libfabric prototype requested combined CQ sizes of
  256, 256, 260 and 516 for windows 43, 64, 128 and 256. The two largest
  windows therefore also changed CQ size. The full-duplex, wider connection
  scaling, RXE, TLS gRPC and independent DMA qualification gates in the
  [design](../../../read-ring.md#validation-and-rollout) remain open.

## Reproduction and provenance

Same [two-core UK South Azure pair](../archive/2026-12-29/README.md#test-environment), primary
MANA RoCEv2 port, Ubuntu 26.04.1, kernel `7.0.0-1024-azure`, libfabric
2.1.0 verbs and [private MANA provider](../archive/2026-12-29/README.md#measured-software).
Isolated builds used net-bench `d1c352e`, rdma-io `d18d659` and
libfabric-io `7f0f79c`. The transport patches implement native tag 8
and `LFR2`; set `REPOST_WINDOW` on **both** prototype endpoints. Native
and libfabric retain separate wire formats. The stock CLI cannot enable
the prototype. These offline previews describe each arm's loads:

```sh
preview() {
    just bench sweep --dry-run --flavor rdma-read-busy,fabric-read-busy \
        --workload echo --payload "$1" --threads 2 --connections 2 \
        --in-flight "$2" --warmup 1 --duration 3 --repeats "$3"
}
preview 64 256 4
preview 64 32 2
preview 65536 4 2
```

The runner rotated discovery order and alternated confirmation pairs.
It verified staged hashes and used `warn` logging. Discovery client gap
probes were common to all arms; only counter builds collected internal
feedback timing. The eight original and head-only discovery executables
matched the [previous control and pressure hashes](../archive/2026-12-29/matched.md#sender-guard-experiment).

<details>
<summary>Additional SHA-256 digests</summary>

```text
09070e54619c05af5a79b6f44930988b928ffc6c1fffeac3f4f5bb6c1029de99  counter-stall-rdma-server
ec48b576301df6741744885892249d8f108738840cf8f037dd6009c5f42644f7  counter-stall-rdma-client
e2d5be7e3fbcc01ef3dbd84dde2e60c618f61f941fb5e303c46958d71f7c8f67  counter-stall-libfabric-server
aeeb37a910cdf23c35f3c7b00e2c0fbdb64a58d77ac6e024fcec63f8e7966b04  counter-stall-libfabric-client
f52680145d08ed22b3a723c0ebeeabec51cd4fb209b73e3ec95608c9c2a9191d  cleanctrl-stall-rdma-server
9e02d03baf2293320436b5d236a3aedcc3aabfebeb7b7705c89572660f7c7e51  cleanctrl-stall-rdma-client
39799425dcaed3fe3d370199cd683e9c99edd53a9ecf12a417866f1e0e1f594e  cleanctrl-stall-libfabric-server
3eb8dd1ce6f1a1613cf65a10551e67b4ab64e467044ce2d36ac37ced0f1f54bf  cleanctrl-stall-libfabric-client
1a03cc9884cb6fdc8c97f4b6c671119df2bb86dd65e9528fd579e81b6075dd5a  cleancounter-stall-rdma-server
3c0e5885cf122660c74f3b4ab03f97f6a3af9f620ea2b64a28e2553d209588d0  cleancounter-stall-rdma-client
d54069cba286645d92a1dc8810bc409ad20545d5894b499f52189d255b7bef83  cleancounter-stall-libfabric-server
547bc6d80a8424ec8c66fd5267a739652e5eb5b50bbf7ed72c3806432c1bebcd  cleancounter-stall-libfabric-client
```

</details>

## Early feedback experiment

**Requesting feedback before notification slots ran out recovered the
depth-32 throughput loss.** In 60 fresh confirmations, both prototypes
reached at least 95% of the original median at every tested echo load.
The lowest ratio was 98.4% for 64 KiB libfabric. This is a two-connection
result, not a recommendation to change deployment defaults. The subsequent
[connection scaling and TLS gRPC study](read-ring-scaling.md) found setup
failures and long RPCs that the two-connection echo study did not cover.

The follow-up used the same hosts, loads, send depth, wire formats and
selected notification windows as above. After an accepted write the sender
requests feedback if the number of remaining notification slots is at or
below the threshold and no READ is outstanding. It can still use the
remaining slots. This changes neither the hard limit nor the release rules.
Unlike the [earlier half-window guard](../archive/2026-12-29/matched.md#sender-guard-experiment),
the threshold tracks successful receive replacements, not unread records.

### Threshold selection

At 64 B/depth 32, three runs per transport and policy compared the
original, on-pressure counter and four positive thresholds. The original
medians were 184,760.0 native and 202,210.7 libfabric echoes/s. Zero
disables early notification refresh but retains byte and SQ refreshes.
Wait is the [instrumented notification-blocked time](#where-writers-waited)
per client connection; READs are client feedback READs per 1,000 WRITEs.

| Slots left | Native echoes/s | Wait ms | READs | Libfabric echoes/s | Wait ms | READs |
|---:|---:|---:|---:|---:|---:|---:|
| 0 | 170,101.0 | 826.486 | 7.925 | 163,048.0 | 413.401 | 3.917 |
| 16 | 212,701.0 | 481.513 | 9.090 | 179,437.0 | 282.462 | 4.180 |
| 32 | 215,884.3 | 0.004 | 10.515 | 191,031.0 | 0.002 | 4.471 |
| 48 | 210,286.7 | 0.000 | 12.633 | 200,330.3 | 0.000 | 4.811 |
| 64 | 203,325.7 | 0.000 | 15.830 | 210,486.0 | 0.000 | 5.212 |

Select the highest median among positive thresholds with no observed
100 ms reply gap, client workload RNR or requester timeout on either
host. All four qualified. The winners were **32 remaining out of 128**
for native and **64 out of 256** for libfabric. Libfabric's winner was
the highest threshold tested. No screening sample entered confirmation.

### Three-way confirmation

Each round tested the original sender, the counter on pressure and the
counter with early feedback. The two counter policies used identical
executables. Order rotated across rounds. There were four rounds per
64-byte load and two per 64 KiB load for each transport. Units and timing
are as in [fresh confirmations](#fresh-confirmations). Both changes
compare early feedback with the indicated baseline.

| Transport | Bytes / depth | Original | Pressure | Early | vs original | vs pressure |
|---|---:|---:|---:|---:|---:|---:|
| Native | 64 / 256 | 243,753.5 | 254,506.0 | 275,114.0 | +12.9% | +8.1% |
| Libfabric | 64 / 256 | 248,716.8 | 258,912.2 | 246,249.5 | -1.0% | -4.9% |
| Native | 64 / 32 | 187,404.3 | 153,160.5 | 199,119.2 | +6.3% | +30.0% |
| Libfabric | 64 / 32 | 178,159.8 | 166,886.8 | 207,368.7 | +16.4% | +24.3% |
| Native | 65,536 / 4 | 3.260 | 3.133 | 3.223 | -1.1% | +2.9% |
| Libfabric | 65,536 / 4 | 1.975 | 1.906 | 1.944 | -1.6% | +2.0% |

At depth 32, early feedback beat pressure in all eight pairs. Median
p99 fell from 713.5 to 359 us for native and from 711 to 328 us for
libfabric. Client CPU fell from 12.331 to 9.023 and from 11.965 to
9.630 us/echo respectively. At depth 256 libfabric lost all four pairs
against pressure. The gain is workload-dependent.

### Checks and reproduction

The 96 runs completed 52,858,969 measured echoes with no request errors,
failed attempts, exclusions or replacements. Both connections made
progress and all servers shut down cleanly. The 36 probes recorded no
reply gaps of at least 100 ms. Confirmation removed hot-path probes and
checked 131,089 patterned bytes on each connection before warmup. Its
largest measured early-feedback latency was 5,979 us; confirmation did
not track gaps outside the measurement window.

Neither counter policy saw client workload RNRs or requester timeouts.
One libfabric threshold probe recorded a client setup RNR. Original
controls recorded six client setup RNRs, 49 client workload RNRs and
eight client and one server requester timeouts. No hard error increments,
kernel warnings, residual RDMA resources or installation changes were
observed. Temporary binaries were removed.

Use the [same isolated builds and loads](#reproduction-and-provenance)
with the early-feedback patch. Set `REPOST_WINDOW` and `REPOST_LOW` on
both counter endpoints. For screening set `REPOST_LOW` to 0, 16, 32,
48 or 64, with `preview 64 32 3`. For confirmation use 0 and the
selected threshold with `preview 64 256 4`, `preview 64 32 4` and
`preview 65536 4 2`. Include the original as a separate control in both
phases. The eight original binaries matched the preceding study exactly.

<details>
<summary>Early-feedback counter SHA-256 digests</summary>

```text
3e9321270d9318fdcb90add8c52a575bed6bc1135bfc6ce32fdf904e23692979  counter-stall-rdma-server
ba68b017bf950bacceef0749edf0b8da0388cfb1500fc5e2f1030d23747c343b  counter-stall-rdma-client
3537eaedabf857b7c3247c91f9b346bed8a0e096cce324b73f438e6995bd651d  counter-stall-libfabric-server
0f1d742553516b09fdd0f7feef17c82a10458b4ab33f58f380a0b5e0881f6e8c  counter-stall-libfabric-client
ca25e9466ec3522e2a02c57fa35a86129b3bcf0198ec700da05f70bfce1aec38  cleancounter-stall-rdma-server
43658e88e902b1b106b700b9b1562c6d1ffeb59e2b0fd4d271d27048c55aabd0  cleancounter-stall-rdma-client
235bda72153776a2f81041d1a4dd45c76c93070c43c177f9a77ec40d8c5c8777  cleancounter-stall-libfabric-server
302baf75d51f401df7c191168d10dfa34764822880c3fae05013ff0a8549856f  cleancounter-stall-libfabric-client
```

</details>
