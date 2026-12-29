import llm

import os
import re
import time
import requests
import traceback
from pyylmao.config import BASE_DIR
from pyylmao.helpers import md2irc
from pyylmao.kv import KvContext

API_URL = "https://api.certspotter.com/v1/issuances"

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'^([!?])crt\s+(\S+)$'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        domain = args[1]

        try:
            params = {
                "domain": domain,
                "include_subdomains": "true",
                "expand": "dns_names"
            }
            resp = requests.get(API_URL, params=params, timeout=15)

            if resp.status_code != 200:
                print(f"{nickname}: Failed to fetch certificates for {domain}: HTTP {resp.status_code}")
                return

            data = resp.json()

            if not data:
                print(f"{nickname}: No certificates found for {domain}")
                return

            def sort_key(c):
                return c.get("not_before") or ""
            data_sorted = sorted(data, key=sort_key, reverse=True)

            total = len(data_sorted)
            recent = data_sorted[:15]

            # — Build markdown table for 15 most recent (for IRC via md2irc) — NO HEADING
            md_lines = []
            md_lines.append("| # | Issuer | Valid From | Valid Until | DNS Names |")
            md_lines.append("| --- | --- | --- | --- | --- |")

            for idx, cert in enumerate(recent, start=1):
                issuer = cert.get("issuer_domain", "N/A") or "N/A"
                nb = cert.get("not_before", "") or ""
                na = cert.get("not_after", "") or ""
                if nb:
                    nb = nb.replace("T", " ").replace("Z", "")[:19]
                if na:
                    na = na.replace("T", " ").replace("Z", "")[:19]
                dns_names = cert.get("dns_names", [])
                dns_str = ", ".join(dns_names) if dns_names else "—"
                dns_str = dns_str.replace("|", "\\|")
                if len(dns_str) > 80:
                    dns_str = dns_str[:77] + "..."
                issuer = issuer.replace("|", "\\|")
                md_lines.append(f"| {idx} | {issuer} | {nb} | {na} | {dns_str} |")

            markdown_text = "\n".join(md_lines)

            try:
                md2irc(markdown_text, output_fn=print, term_width=100, table_wrap=True, table_max_width=100)
            except TypeError:
                out = md2irc(markdown_text, term_width=100, table_wrap=True, table_max_width=100)
                if isinstance(out, bytes):
                    out = out.decode('utf-8', errors='ignore')
                if out:
                    for line in out.splitlines():
                        print(line)

            # — Save FULL LIST as PURE ASCII TABLE (no md2irc) —
            settings = KvContext("commands.crt")
            link_template = settings.get("base_url", default="").expect(str)
            if not link_template:
                return
            www_dir = settings.get("www_root", default=str(BASE_DIR / "www")).expect(str)
            timestamp = time.strftime("%Y%m%d-%H%M%S")
            safe_domain = re.sub(r'[^a-zA-Z0-9.-]', '_', domain)
            filename = f"crt-{safe_domain}-{timestamp}.txt"
            filepath = os.path.join(www_dir, filename)
            os.makedirs(www_dir, exist_ok=True)

            headers = ["#", "Issuer", "Valid From", "Valid Until", "DNS Names"]
            rows = []
            for idx, cert in enumerate(data_sorted, start=1):
                issuer = cert.get("issuer_domain", "N/A") or "N/A"
                nb = cert.get("not_before", "") or ""
                na = cert.get("not_after", "") or ""
                if nb:
                    nb = nb.replace("T", " ").replace("Z", "")[:19]
                if na:
                    na = na.replace("T", " ").replace("Z", "")[:19]
                dns_names = cert.get("dns_names", [])
                dns_str = ", ".join(dns_names) if dns_names else "-"
                rows.append([str(idx), issuer, nb, na, dns_str])

            w_idx = max(len(headers[0]), max(len(r[0]) for r in rows)) if rows else 3
            w_idx = max(w_idx, 3)
            w_issuer = 30
            w_from = 19
            w_until = 19
            w_dns = 60

            def fmt_cell(text, width):
                text = str(text).replace("\n", " ").replace("\r", "")
                if len(text) > width:
                    return text[:width-3] + "..."
                return text

            def wrap_dns(text, width):
                if len(text) <= width:
                    return [text]
                parts = text.split(", ")
                lines = []
                cur = ""
                for p in parts:
                    add = p if not cur else ", " + p
                    if len(cur) + len(add) <= width:
                        cur += add
                    else:
                        if cur:
                            lines.append(cur)
                            cur = p
                            while len(cur) > width:
                                lines.append(cur[:width-3] + "...")
                                cur = cur[width-3:]
                                if len(cur) <= width:
                                    break
                        else:
                            while len(p) > width:
                                lines.append(p[:width])
                                p = p[width:]
                            cur = p
                if cur:
                    lines.append(cur)
                return lines

            def border(char="-", sep="+"):
                return sep + sep.join([char * (w + 2) for w in [w_idx, w_issuer, w_from, w_until, w_dns]]) + sep

            def row_line(cells, widths):
                padded = []
                for c, w in zip(cells, [w_idx, w_issuer, w_from, w_until, w_dns]):
                    padded.append(" " + fmt_cell(c, w).ljust(w) + " ")
                return "|" + "|".join(padded) + "|"

            top = border("-", "+")
            sep = border("-", "+")
            sep_eq = border("=", "+")
            header_line = row_line(headers, [w_idx, w_issuer, w_from, w_until, w_dns])

            out_lines = []
            out_lines.append("=" * 150)
            out_lines.append(f"  Certificate Transparency Log — {domain}")
            out_lines.append(f"  Total issuances: {total} | Sorted by not_before DESC")
            out_lines.append(f"  Generated: {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}")
            out_lines.append("=" * 150)
            out_lines.append("")
            out_lines.append(top)
            out_lines.append(header_line)
            out_lines.append(sep_eq)

            for r in rows:
                idx_s, issuer_s, nb_s, na_s, dns_s = r
                dns_wrapped = wrap_dns(dns_s, w_dns)
                first_dns = dns_wrapped[0] if dns_wrapped else ""
                out_lines.append(row_line([idx_s, fmt_cell(issuer_s, w_issuer), nb_s, na_s, first_dns], [w_idx, w_issuer, w_from, w_until, w_dns]))
                for extra in dns_wrapped[1:]:
                    out_lines.append(row_line(["", "", "", "", extra], [w_idx, w_issuer, w_from, w_until, w_dns]))
                out_lines.append(sep)

            out_lines.append("")
            out_lines.append("=" * 150)
            out_lines.append(f"End of log — {total} certificate(s) listed.")
            out_lines.append("=" * 150)

            final_content = "\n".join(out_lines) + "\n"

            with open(filepath, "w", encoding="utf-8") as f:
                f.write(final_content)

            filesize = os.path.getsize(filepath)
            size_str = f"{filesize / 1024:.2f} KB" if filesize > 1024 else f"{filesize} bytes"
            link = link_template.format(filename=filename)
            print(f"{nickname}: Full log: {total} certificates saved as {filename} ({size_str})")
            print(f"{nickname}: {link}")

        except Exception as e:
            print(f"{nickname}: Error: {e}")
            traceback.print_exc()
