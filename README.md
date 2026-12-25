# Zero Tune

**Zero Tune** is a benchmark- and configuration-sweep utility for measuring how QEMU/KVM host settings affect the runtime performance of [`ljrseals-dev/Zero`](https://github.com/ljrseals-dev/Zero), a compact x86-64 bare-metal operating system with an on-boot local language-model inference workload.

It is an **engineering experiment harness**, not an LLM trainer, model tuner, kernel, hypervisor, or replacement for Zero. It generates reproducible QEMU launch scripts, optionally coordinates a Brute Genius search plan, collects repeated benchmark measurements, and ranks configurations using measured inference throughput and warm-cache latency.

## What it is used for

Zero Tune helps answer a practical systems-engineering question:

> Which supported QEMU/KVM host configuration gives the best measured prefill throughput, decode throughput, and warm-cache latency for this Zero workload on this host?

It sweeps five runtime controls:

| Parameter | Values | Purpose |
| --- | --- | --- |
| `vcpus` | 4, 8, 16 | Guest virtual CPU count |
| `pin` | off / on | Optionally pin the QEMU process to host CPUs using `taskset` |
| `fifo` | off / on | Optionally request a FIFO real-time scheduling policy |
| `mlock` | off / on | Optionally request locked guest memory via QEMU `mem-lock` overcommit |
| `align2m` | off / on | Optionally request 2 MiB alignment for the file-backed model memory |

The Cartesian product contains **48 configurations** (3 × 2 × 2 × 2 × 2). A launch script is generated for each configuration.

## Engineering diagram

```mermaid
flowchart TD
    A["Zero Tune: zero_tune.py"] --> B["Load configuration space<br/>48 QEMU/KVM combinations"]
    C["ljrseals-dev/Zero checkout"] --> D["Zero ELF + read-only .zappm weights"]
    B --> E["Generate run_00.sh ... run_47.sh"]
    D --> E
    E --> F["QEMU + KVM execution"]
    F --> G["Zero inference workload"]
    G --> H["Benchmark command<br/>prefill_tps / decode_tps / warm_ms"]
    H --> I["Repeated measurements<br/>median across repetitions"]
    I --> J["results.csv"]
    J --> K["Normalized composite score"]
    K --> L["Rank measured configurations"]
    B -. optional planning .-> M["Brute Genius MCP registry"]
    M -. plan / launch / status / cleanup .-> N["Search orchestration only"]
    N -. does not supply Zero benchmark scores .-> K
```

### Data flow

1. The harness reads the Zero checkout path from `ZERO_DIR`.
2. It builds the 48 combinations in the declared search space.
3. It writes one executable QEMU launch script per combination under `zero_tune_out/`.
4. If configured, it can submit the search space to a Brute Genius MCP server. Registry results are informational planning output; they are **not** treated as Zero performance measurements.
5. If `ZERO_BENCH_CMD` is configured, each eligible, not-yet-measured configuration is run for the requested number of repetitions.
6. The final stdout line from each benchmark invocation is parsed as JSON, and the median of each metric is written to `results.csv`.
7. Only configurations with recorded measurements are ranked.

## Scoring model

The harness compares each measured configuration with the baseline values embedded in the script:

| Metric | Baseline | Better direction |
| --- | ---: | --- |
| Prefill throughput | 277.6 tokens/s | Higher |
| Decode throughput | 37.6 tokens/s | Higher |
| Warm-cache latency | 93 ms | Lower |

The composite score is the unweighted mean of three normalized ratios:

```text
prefill_ratio = measured_prefill_tps / 277.6
decode_ratio  = measured_decode_tps  / 37.6
warm_ratio    = 93.0 / measured_warm_ms

score = (prefill_ratio + decode_ratio + warm_ratio) / 3
```

These baseline figures are reference values recorded in the script, not a promise that a new host will reproduce them. The score is meaningful only when benchmark inputs, Zero build, model weights, host conditions, and measurement procedure are held sufficiently constant. The script reports medians to reduce sensitivity to individual noisy runs.

**No measurement means no ranking.** Without `ZERO_BENCH_CMD` or populated measurements in `zero_tune_out/results.csv`, the harness generates launch scripts and reports that no ranking is available.

## Requirements

- Linux x86-64 host with KVM support and permission to access `/dev/kvm`.
- QEMU system emulator: `qemu-system-x86_64`.
- `taskset` for CPU pinning configurations.
- `chrt` for FIFO scheduling configurations.
- `sudo` and appropriate host authorization for configurations that request FIFO scheduling or memory locking.
- A built Zero ELF at `build/zero-app-os.elf`.
- The model file at `zappm/minicpm5-2b-zeroapp-v21-q8_0.zappm`.
- Python 3.10+ (the script uses standard-library modules; optional Brute Genius orchestration additionally requires `fastmcp`).
- An external benchmark runner if automatic measurement is desired.

See the [Zero repository](https://github.com/ljrseals-dev/Zero) for the operating-system source, build instructions, model layout, and QEMU boot requirements. Zero's documented QEMU setup uses KVM, an x86-64 host CPU, NVDIMM-backed read-only model weights, and a built `zero-app-os.elf`.

## Configuration

The script accepts these environment variables:

| Variable | Required | Description |
| --- | --- | --- |
| `ZERO_DIR` | No | Zero checkout containing `build/zero-app-os.elf` and `zappm/`; defaults to the current directory |
| `ZERO_BENCH_CMD` | No | Command prefix used as `$ZERO_BENCH_CMD run_NN.sh`; its last stdout line must be a JSON object with `prefill_tps`, `decode_tps`, and `warm_ms` |
| `BRUTE_SERVER` | When Brute Genius is enabled | Path/address expected by the FastMCP client for the Brute Genius MCP server |

The optional Brute Genius planner is invoked unless `--no-brute` is supplied. The script currently requests a maximum planning cost of **USD 0.50**. This is a planner budget parameter; it is not a guarantee of actual cost or a performance result. Review the connected server and its authorization before enabling it.

## Usage

From the directory containing `zero_tune.py`:

```bash
# Generate launch scripts and results.csv without Brute Genius
ZERO_DIR=/path/to/Zero python3 zero_tune.py --no-brute

# Run automatic benchmark repetitions (benchmark runner must be configured)
ZERO_DIR=/path/to/Zero \
ZERO_BENCH_CMD="/path/to/benchmark-wrapper" \
python3 zero_tune.py --no-brute --reps 3
```

The benchmark wrapper is called with one generated run script as its final argument. It must execute the configuration and print a final JSON line, for example:

```json
{"prefill_tps": 277.6, "decode_tps": 37.6, "warm_ms": 93.0}
```

Use a wrapper that captures the actual Zero benchmark output and returns those three numeric fields. Do not fabricate results or use the planner's registry objective as a substitute for running Zero.

For manual measurement, run the generated scripts under controlled conditions and populate `zero_tune_out/results.csv` with the measured values. Preserve the configuration ID-to-script mapping.

## Output

```text
zero_tune_out/
├── run_00.sh
├── run_01.sh
├── ...
├── run_47.sh
└── results.csv
```

The CSV contains the configuration ID, all five configuration parameters, and any available measurements:

- `prefill_tps`
- `decode_tps`
- `warm_ms`

The harness prints up to the top 10 measured configurations, their component ratios, composite score, required privilege level, and generated QEMU command.

## Safety and operational notes

- **FIFO scheduling is privileged and risky.** The script labels this configuration as requiring host root; a real-time scheduling policy can starve or stall other host work. Do not enable it on a production or shared host without a controlled test environment and recovery path.
- **Memory locking is privileged.** It may require host root or an increased memlock limit and can reduce memory available to the host.
- **CPU pinning is host-specific.** Validate CPU numbering, topology, and available CPUs before running. Pinning can reduce performance if it conflicts with host scheduling or SMT placement.
- **Model weights are mapped read-only.** Keep the expected model artifact and path fixed across comparisons.
- **The harness starts virtual machines.** Inspect generated shell scripts and commands before execution; run only on a host where you are authorized to use KVM and the requested privileges.
- **No automatic tuning claim.** The tool measures and ranks the configurations it actually runs. It does not prove that a configuration is universally optimal.

## Interpretation and reproducibility

For comparable results, record at least:

- Zero repository commit and build artifact hash.
- Model artifact identity and SHA-256.
- Host CPU model, microcode, kernel, RAM, and KVM/QEMU versions.
- Exact configuration ID and generated QEMU command.
- Benchmark command/version, workload, warm-up procedure, and repetition count.
- Raw per-run measurements as well as the median summary.
- Host load and any thermal or power-management conditions that could affect results.

Do not compare scores from different model files, Zero builds, benchmark workloads, or materially different hosts as if they were directly equivalent.

## Relationship to Zero

Zero Tune is a companion engineering utility for the [`ljrseals-dev/Zero` repository](https://github.com/ljrseals-dev/Zero). Zero is the guest system and inference workload being measured; Zero Tune is the host-side experiment harness that generates QEMU/KVM configurations and records their measured performance. The projects have separate responsibilities and should be versioned and evaluated independently.

## License

No license is declared here. Add a license only after confirming the intended licensing terms for this repository and its relationship to the Zero project.
