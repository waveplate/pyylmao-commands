"""Upload storage and retention, owned by the reloadable dccbin command."""

import os
import sys
import threading
import time

from pyylmao.config import enabled_in_conf

_lock = threading.RLock()
_cleanup_thread = None


def cleanup_old_uploads(kv, logger):
    with _lock:
        now = time.time()
        web_root = kv.get('web_root').expect(str)
        retention = kv.get('file_retention_length').expect(int)
        uploads = kv.get('uploads', default=[]).expect(list)
        remaining = []
        for upload in uploads:
            if now - upload['timestamp'] <= retention:
                remaining.append(upload)
                continue
            file_path = os.path.join(upload.get('web_root', web_root), upload['unique_name'])
            try:
                os.remove(file_path)
                logger.info('Deleted expired upload: %s', upload['unique_name'])
            except FileNotFoundError:
                pass
            except OSError:
                logger.exception('Failed to delete expired file %s', file_path)
                remaining.append(upload)
        if len(remaining) != len(uploads):
            kv.set('uploads', remaining).expect()


def store_upload(kv, metadata):
    with _lock:
        kv.append('uploads', metadata).expect()


def start_cleanup(kv, logger):
    """Start maintenance on the first offer; stop when disabled or reloaded."""
    global _cleanup_thread
    with _lock:
        if _cleanup_thread is not None and _cleanup_thread.is_alive():
            return
        module = sys.modules[__name__]

        def maintain():
            while sys.modules.get(__name__) is module and enabled_in_conf('dccbin'):
                try:
                    cleanup_old_uploads(kv, logger)
                except Exception:
                    logger.exception('Failed to clean up old DCC uploads')
                time.sleep(60)

        _cleanup_thread = threading.Thread(target=maintain, name='dccbin-cleanup', daemon=True)
        _cleanup_thread.start()
