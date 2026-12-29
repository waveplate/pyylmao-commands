import os
import time
import struct
import socket
import sys
import threading
import logging
import mimetypes
import llm
from pyylmao.connector import connection as irc_connection
from pyylmao.kv.backends.sqlite import KvContext
from ._uploads import cleanup_old_uploads, start_cleanup, store_upload

class Command(llm.Toolbox):
    name = 'DCC uploads'
    class_name = 'DCCBinCommand'
    pattern = r'^DCC SEND\s+("[^"]+"|\S+)\s+(\d+)\s+(\d+)\s*(\d+)?'
    trigger_on = 'ctcp'
    match_field = 'text'

    def __init__(self, event=None, args=None, connection=None, logger=None):
        super().__init__()
        self.event = event
        self.args = args or []
        self.connection = connection if connection is not None else irc_connection
        self.kv = KvContext('commands.dccbin')
        self.logger = logger or logging.getLogger('pyylmao.commands.dccbin')

    def _load_settings(self):
        try:
            def load_val(key, val_type, check=None, err_msg=None):
                val = self.kv.get(key).expect(val_type)
                if val is None or (isinstance(val, (str, list)) and not val) or (check and not check(val)):
                    raise ValueError(err_msg or f"KV store entry '{key}' is invalid or empty")
                return val

            self.web_root = load_val('web_root', str)
            self.max_size = load_val('max_file_size', int, lambda v: v > 0, "KV store entry 'max_file_size' must be a positive integer")
            self.retention_length = load_val('file_retention_length', int, lambda v: v > 0, "KV store entry 'file_retention_length' must be a positive integer")
            self.allowed_mimetypes = load_val('allowed_mimetypes', list)
            self.connection_timeout = load_val('connection_timeout', int, lambda v: v > 0, "KV store entry 'connection_timeout' must be a positive integer")
            self.download_uri = load_val('download_uri', str)

        except Exception as e:
            # Write error to log file
            self.logger.error(f"Configuration validation failed: {e}")
            # Throw the error
            raise e

    def get_web_root(self) -> str:
        return self.web_root

    def cleanup_old_uploads(self):
        try:
            cleanup_old_uploads(self.kv, self.logger)
        except Exception as e:
            self.logger.error(f"Failed to clean up old uploads: {e}")

    def _onload(self):
        # Triggered when CTCP matches the DCC SEND pattern
        self._load_settings()
        # Clean up old files first
        self.cleanup_old_uploads()
        start_cleanup(self.kv, self.logger)
        # Run the actual socket connection in a separate thread so it doesn't block the bot
        threading.Thread(target=self._handle_transfer_thread, daemon=True).start()

    def _handle_transfer_thread(self):
        filename_raw = self.args[0]
        if filename_raw.startswith('"') and filename_raw.endswith('"'):
            filename = filename_raw[1:-1]
        else:
            filename = filename_raw

        filename = os.path.basename(filename)
        _, ext = os.path.splitext(filename)

        try:
            ip_num = int(self.args[1])
            peer_address = socket.inet_ntoa(struct.pack('!I', ip_num))
            peer_port = int(self.args[2])
            filesize = int(self.args[3]) if self.args[3] else 0
        except (ValueError, IndexError, struct.error) as e:
            self.logger.error(f"Failed to parse DCC SEND params: {e}")
            return

        nick = self.event.nickname

        if filesize > self.max_size:
            self.logger.warning(f"Rejecting DCC SEND from {nick}: {filename} is too large ({filesize} bytes)")
            if self.connection:
                self.connection.notice(nick, f"File too large (> {self.max_size // (1024*1024)}MB)")
            return

        # Prepare storage
        web_root = self.get_web_root()
        os.makedirs(web_root, exist_ok=True)

        # Generate unique name
        import string
        import random
        chars = string.ascii_letters + string.digits
        unique_id = ''.join(random.choice(chars) for _ in range(4))
        unique_name = f"{unique_id}{ext}"
        temp_path = os.path.join(web_root, f".tmp_{unique_name}")

        if self.connection:
            self.connection.notice(nick, "DCC SEND request received. Connecting...")

        # Connect to sender
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(float(self.connection_timeout))
        try:
            s.connect((peer_address, peer_port))
        except Exception as e:
            s.close()
            self.logger.error(f"Failed to connect to DCC port {peer_port}: {e}")
            if self.connection:
                self.connection.notice(nick, f"Error: Failed to connect to your DCC port ({peer_port}).")
            return

        self.logger.info(f"Started DCC download thread: {filename} (as {unique_name}) from {nick} ({peer_address}:{peer_port})")

        try:
            received = 0
            with open(temp_path, "wb") as f:
                while True:
                    data = s.recv(4096)
                    if not data:
                        break
                    received += len(data)
                    if received > self.max_size:
                        raise ValueError("File limit exceeded")
                    f.write(data)
                    # Send ACK (4 bytes total received)
                    s.sendall(struct.pack("!I", received & 0xFFFFFFFF))
        except Exception as e:
            self.logger.error(f"DCC transfer failed: {e}")
            if os.path.exists(temp_path):
                os.remove(temp_path)
            if self.connection:
                self.connection.notice(nick, f"Transfer aborted: {e}")
            return
        finally:
            s.close()

        # Success! Renaming and verifying
        final_path = os.path.join(web_root, unique_name)
        try:
            os.rename(temp_path, final_path)
        except Exception as e:
            self.logger.error(f"Failed to rename temp file: {e}")
            if os.path.exists(temp_path):
                os.remove(temp_path)
            if self.connection:
                self.connection.notice(nick, "Transfer aborted: Internal error")
            return

        # Verify file type without subprocess
        mime = None
        try:
            import magic
            mime = magic.from_file(final_path, mime=True)
        except ImportError:
            try:
                import filetype
                kind = filetype.guess(final_path)
                if kind:
                    mime = kind.mime
            except ImportError:
                try:
                    import puremagic
                    mime = puremagic.from_file(final_path, mime=True)
                except ImportError:
                    pass

        if mime is not None:
            # Check if mime matches any pattern in self.allowed_mimetypes
            is_allowed = False
            for allowed in self.allowed_mimetypes:
                if allowed.endswith("/*"):
                    prefix = allowed[:-2]
                    if mime.startswith(prefix):
                        is_allowed = True
                        break
                elif mime == allowed:
                    is_allowed = True
                    break

            if not is_allowed:
                self.logger.warning(f"File type verification failed: {filename} ({mime}) not in allowed_mimetypes")
                if os.path.exists(final_path):
                    os.remove(final_path)
                if self.connection:
                    self.connection.notice(nick, f"File type not allowed. Allowed types: {', '.join(self.allowed_mimetypes)}")
                return
        else:
            # Skip confirming the filetype, fallback to guess by extension for metadata
            mime = mimetypes.guess_type(final_path)[0] or "application/octet-stream"

        # Store metadata in KV
        metadata = {
            'original_name': filename,
            'unique_name': unique_name,
            'mime': mime,
            'size': received,
            'nick': nick,
            'ip': peer_address,
            'web_root': web_root,
            'timestamp': time.time()
        }

        try:
            store_upload(self.kv, metadata)
        except Exception as e:
            self.logger.error(f"Failed to write metadata to KV store: {e}")

        self.logger.info(f"DCC download complete: {unique_name}")

        # Construct download link from self.download_uri
        link = None
        try:
            download_uri = self.download_uri
            if "{filename}" in download_uri:
                link = download_uri.format(filename=unique_name)
            elif "{}" in download_uri:
                link = download_uri.format(unique_name)
            else:
                link = f"{download_uri.rstrip('/')}/{unique_name}"
        except Exception as e:
            self.logger.error(f"Failed to format download_uri: {e}")

        if not link:
            self.logger.error(f"Failed to construct download link, download_uri={self.download_uri!r}")
            link = unique_name

        # Send NOTICE to uploader
        if self.connection:
            try:
                self.connection.notice(nick, f"File received: {unique_name}")
                self.connection.notice(nick, f"Upload complete! Link: {link}")
            except Exception:
                self.logger.exception('Failed to notify uploader %s', nick)

        # Format human-readable size
        def format_size(bytes_size):
            for unit in ['B', 'KB', 'MB']:
                if bytes_size < 1024.0:
                    return f"{bytes_size:.1f} {unit}"
                bytes_size /= 1024.0
            return f"{bytes_size:.1f} GB"

        formatted_size = format_size(received)
        broadcast_msg = f"New upload: {link} (Size: {formatted_size}, Uploaded by: {nick})"

        # The adapter exposes the channels managed by the ircrobots backend.
        try:
            adapter = getattr(self.event, 'adapter', None)
            bot = getattr(adapter, 'bot_instance', None)
            if bot is None:
                # Read the live instance from whichever bot layout is running.
                for module_name in ('pyylmao.adapters.irc', 'pyylmao.ircbot'):
                    module = sys.modules.get(module_name)
                    bot = getattr(module, 'bot', None)
                    if bot is not None:
                        break

            if bot is not None:
                channels = list(bot.channels.keys())
            elif adapter is not None:
                channels = list(adapter.get_channels())
            else:
                # Same channel-state source used by the IRC command's channel_list tool.
                channels = list(KvContext('pyylmao.irc').get('channels', default={}).expect(dict))

            if not channels:
                self.logger.error("No channels found for broadcast, link not broadcast")
            else:
                self.logger.info(f"Broadcasting upload link to {channels}: {broadcast_msg}")

            for chan in channels:
                try:
                    irc_connection.privmsg(chan, broadcast_msg)
                except Exception as e:
                    self.logger.error(f"Failed to broadcast to {chan}: {e}")
        except Exception as e:
            self.logger.error(f"Failed to broadcast upload notice to channels: {e}")
