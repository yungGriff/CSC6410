

import argparse
import json
import random
import re
import statistics
from pathlib import Path



#Summarize my actual iperf3 results

def read_result(file_name):

    with open(file_name, "r", encoding="utf-8") as file:
        data = json.load(file)

    sent = data["end"]["sum_sent"]
    received = data["end"]["sum_received"]

    sender_mbps = sent["bits_per_second"] / 1_000_000
    receiver_mbps = received["bits_per_second"] / 1_000_000
    retransmits = sent.get("retransmits", 0)

    return sender_mbps, receiver_mbps, retransmits


def summarize_results(folder):

    file_pattern = re.compile(
        r"^(cubic|reno)_loss(\d+(?:\.\d+)?)_run\d+\.json$",
        re.IGNORECASE
    )

    results = {}

    for file_name in folder.glob("*.json"):
        match = file_pattern.match(file_name.name)

        if match is None:
            continue

        algorithm = match.group(1).lower()
        loss_rate = float(match.group(2))
        group_name = (loss_rate, algorithm)

        try:
            sender, receiver, retransmits = read_result(file_name)
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
            print("Could not read", file_name.name, "-", error)
            continue

        if group_name not in results:
            results[group_name] = []

        results[group_name].append((sender, receiver, retransmits))

    print("\nACTUAL MININET RESULTS")
    print("Average throughput +/- sample standard deviation")
    print()
    print(
        f"{'Loss %':>7}  {'Algorithm':<9}  {'Runs':>4}  "
        f"{'Sender Mbps':>20}  {'Receiver Mbps':>22}  {'Retransmits':>12}"
    )
    print("-" * 86)

    if len(results) == 0:
        print("No matching JSON files were found.")
        print("Check that the files are in the folder supplied to the script.")
        return

    for loss_rate, algorithm in sorted(results):
        runs = results[(loss_rate, algorithm)]

        sender_values = [run[0] for run in runs]
        receiver_values = [run[1] for run in runs]
        retransmit_values = [run[2] for run in runs]

        sender_average = statistics.mean(sender_values)
        receiver_average = statistics.mean(receiver_values)
        retransmit_average = statistics.mean(retransmit_values)

        #Sample standard deviation shows how much the runs varied.
        if len(runs) > 1:
            sender_sd = statistics.stdev(sender_values)
            receiver_sd = statistics.stdev(receiver_values)
        else:
            sender_sd = 0
            receiver_sd = 0

        print(
            f"{loss_rate:7.2f}  {algorithm.upper():<9}  {len(runs):4d}  "
            f"{sender_average:7.3f} +/- {sender_sd:<7.3f}  "
            f"{receiver_average:7.3f} +/- {receiver_sd:<7.3f}  "
            f"{retransmit_average:12.2f}"
        )

    print()
    print("Retransmissions are taken from the iperf3 sender summary.")
    print("The script does not count a missing or invalid file as a zero result.")


#Week 5 Class 2 AIMD vs. rate-based model


MSS = 1448
RATE_MBPS = 20
BASE_RTT = 0.100

#Packets that can be delivered during one base RTT.
C = RATE_MBPS * 1_000_000 * BASE_RTT / (MSS * 8)

#model uses a buffer equal to one BDP.
BUFFER_SIZE = C

#600 slots of 100 ms each gives a simulated time of 60 seconds.
SLOTS = 600

LOSS_RATES = [0.0, 0.001, 0.005, 0.01, 0.02, 0.05]

#The rate-based model repeats these sending gains.
GAIN_CYCLE = [1.25, 0.75, 1, 1, 1, 1, 1, 1]


def count_random_losses(random_generator, packet_count, loss_rate):
    """Count how many delivered packets are randomly lost."""
    lost = 0

    for packet in range(int(packet_count)):
        if random_generator.random() < loss_rate:
            lost += 1

    return lost


def send_through_bottleneck(queue, offered_packets):

    #link can deliver up to C packets per slot. Packets that do not fit in the buffer are dropped.

    delivered = min(queue + offered_packets, C)

    queue = queue + offered_packets - delivered
    overflow_drops = max(0, queue - BUFFER_SIZE)

    queue = queue - overflow_drops

    return delivered, queue, overflow_drops


def run_aimd(loss_rate, seed=1):

    random_generator = random.Random(seed)

    congestion_window = 10.0
    queue = 0.0
    received_packets = 0.0
    rtt_results = []
    slow_start = True

    for slot in range(SLOTS):
        #larger queue makes the round trip take longer.
        rtt_factor = 1 + queue / C
        offered_packets = congestion_window / rtt_factor

        delivered, queue, overflow_drops = send_through_bottleneck(
            queue, offered_packets
        )

        random_drops = count_random_losses(
            random_generator, delivered, loss_rate
        )

        received_packets += delivered - random_drops

        if overflow_drops > 0 or random_drops > 0:
            congestion_window = max(congestion_window / 2, 1.0)
            slow_start = False
        elif slow_start:
            congestion_window = congestion_window * 2
        else:
            congestion_window = congestion_window + 1

        current_rtt = BASE_RTT * (1 + queue / C)
        rtt_results.append(current_rtt)

    return received_packets, rtt_results


def run_rate_based(loss_rate, seed=1):

    #Run the simplified BBR-like rate-based sender.


    random_generator = random.Random(seed)

    bandwidth_samples = []
    rtt_samples = []

    queue = 0.0
    received_packets = 0.0

    sending_rate = 10.0
    mode = "startup"
    plateau_count = 0
    best_delivery = 0.0
    cycle_position = 0

    for slot in range(SLOTS):
        #Estimate bandwidth using the last 10 delivery samples.
        if bandwidth_samples:
            bandwidth = max(bandwidth_samples[-10:])
        else:
            bandwidth = sending_rate

        #Estimate the minimum RTT using the last 100 RTT samples.
        if rtt_samples:
            propagation_rtt = min(rtt_samples[-100:])
        else:
            propagation_rtt = BASE_RTT

        if mode == "startup":
            if bandwidth_samples:
                offered_packets = 2.89 * bandwidth
            else:
                offered_packets = sending_rate

        elif mode == "drain":
            offered_packets = bandwidth / 2.89

        else:
            gain = GAIN_CYCLE[cycle_position % len(GAIN_CYCLE)]
            offered_packets = gain * bandwidth
            cycle_position += 1

        # Keep the amount in flight below two times the estimated BDP.
        if bandwidth_samples:
            in_flight_limit = (
                2 * bandwidth * propagation_rtt / BASE_RTT
            )
            offered_packets = min(offered_packets, in_flight_limit)

        delivered, queue, overflow_drops = send_through_bottleneck(
            queue, offered_packets
        )

        random_drops = count_random_losses(
            random_generator, delivered, loss_rate
        )

        received_packets += delivered - random_drops

        bandwidth_samples.append(delivered)

        current_rtt = BASE_RTT * (1 + queue / C)
        rtt_samples.append(current_rtt)

        #Leave startup when delivery stops increasing quickly.
        if mode == "startup":
            if delivered > best_delivery * 1.25:
                best_delivery = delivered
                plateau_count = 0
            else:
                plateau_count += 1

                if plateau_count >= 3:
                    mode = "drain"

        elif mode == "drain" and queue < 1:
            mode = "probe_bw"

    return received_packets, rtt_samples


def convert_packets_to_mbps(packet_count):
    #Convert received packets over the full model run into Mbps
    run_time = SLOTS * BASE_RTT
    megabits_per_second = (
        packet_count * MSS * 8 / run_time / 1_000_000
    )

    return megabits_per_second


def run_class_demo():
    #Print the results of the simplified AIMD and rate-based model
    print("\nCLASS 2 MODEL RESULTS")
    print("These are simulated values, not the Mininet measurements.")
    print(
        f"Bottleneck: {RATE_MBPS} Mb/s | "
        f"Base RTT: {BASE_RTT * 1000:.0f} ms | "
        f"BDP: {C:.1f} packets | "
        f"Buffer: {BUFFER_SIZE:.1f} packets"
    )
    print()

    print(
        f"{'Loss':>8}  {'AIMD Mbps':>10}  {'AIMD RTT ms':>12}  "
        f"{'Rate Mbps':>10}  {'Rate RTT ms':>12}"
    )
    print("-" * 62)

    for loss_rate in LOSS_RATES:
        aimd_packets, aimd_rtts = run_aimd(loss_rate)
        rate_packets, rate_rtts = run_rate_based(loss_rate)

        aimd_mbps = convert_packets_to_mbps(aimd_packets)
        rate_mbps = convert_packets_to_mbps(rate_packets)

        average_aimd_rtt = statistics.mean(aimd_rtts) * 1000
        average_rate_rtt = statistics.mean(rate_rtts) * 1000

        print(
            f"{loss_rate * 100:7.1f}%  {aimd_mbps:10.2f}  "
            f"{average_aimd_rtt:12.1f}  {rate_mbps:10.2f}  "
            f"{average_rate_rtt:12.1f}"
        )

    print()
    print(
        "This model is a simplified demonstration. It does not implement "
        "the full TCP Reno, CUBIC, or BBR algorithms."
    )




def main():
    #Read command-line options and run the requested part of the scrip
    parser = argparse.ArgumentParser(
        description="Summarize Experiment 5 results and run the Week 5 model."
    )

    parser.add_argument(
        "folder",
        nargs="?",
        default=".",
        help="Folder containing the iperf3 JSON files."
    )

    parser.add_argument(
        "--summary-only",
        action="store_true",
        help="Only summarize the real Mininet results."
    )

    parser.add_argument(
        "--model-only",
        action="store_true",
        help="Only run the Class 2 teaching model."
    )

    args = parser.parse_args()

    if args.summary_only and args.model_only:
        parser.error("Use either --summary-only or --model-only, not both.")

    if not args.model_only:
        summarize_results(Path(args.folder))

    if not args.summary_only:
        run_class_demo()


if __name__ == "__main__":
    main()
