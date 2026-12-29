import llm

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'^!qrng (\d+) (\d+)$'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''


        import sys
        import requests

        # Parse minimum and maximum from args
        try:
            min_val = int(args[0])
            max_val = int(args[1])
        except (IndexError, ValueError):
            sys.stderr.write("Usage: <min> <max>\n")
            sys.exit(1)

        if min_val > max_val:
            sys.stderr.write("Error: min must be <= max\n")
            sys.exit(1)

        range_size = max_val - min_val + 1
        if range_size == 1:
            print(min_val)
            sys.exit(0)

        # Determine the number of bits needed for unbiased sampling
        if (range_size & (range_size - 1)) == 0:
            # exact power of two
            bits_needed = range_size.bit_length() - 1
        else:
            bits_needed = range_size.bit_length()
        bytes_needed = (bits_needed + 7) // 8

        api_url = "https://qrng.anu.edu.au/wp-content/plugins/colours-plugin/get_one_hex.php"

        # Rejection sampling loop
        while True:
            bits_buffer = ""
            for _ in range(bytes_needed):
                try:
                    resp = requests.get(api_url)
                    resp.raise_for_status()
                    hex_str = resp.text.strip()
                    # Validate that we got exactly 2 hex digits
                    if len(hex_str) != 2 or any(c not in "0123456789abcdefABCDEF" for c in hex_str):
                        raise ValueError(f"Invalid hex sequence: {hex_str}")
                    byte_val = int(hex_str, 16)
                except Exception as e:
                    sys.stderr.write(f"Error fetching random hex: {e}\n")
                    sys.exit(1)

                # Append the 8 bits of this byte to our buffer
                bits_buffer += format(byte_val, "08b")

            # Take only the bits we need
            candidate_bits = bits_buffer[:bits_needed]
            candidate = int(candidate_bits, 2)
            if candidate < range_size:
                print(min_val + candidate)
                break

