"""Durable MQTT consumer: acknowledge only after commit; bounded retry queue."""
from __future__ import annotations

import logging
import os
import queue
import shutil
import signal
import threading
import time
from collections import Counter

from .messaging.contracts import decode
from .messaging.errors import MessagingError
from .messaging.client import MqttSettings
from .messaging.events import availability
from .messaging.contracts import encode
from .messaging.topics import availability_topic
from .storage import Store

LOG=logging.getLogger(__name__)

#: Free space below which low-disk mode starts (ADR 0007, issue #26).
MIN_FREE_BYTES=2*1024**3
#: Kinds dropped in low-disk mode: the dominant volume and the least valuable
#: long term. Detections and availability are still stored.
SHED_WHEN_LOW_DISK=frozenset({'environment','health'})
#: Seconds between two free-space checks; statvfs per message would be waste.
DISK_CHECK_SECONDS=5


class Ingestor:
    """Worker owns SQLite; network thread enqueues at most capacity metadata messages.

    A rejected queue entry is never ACKed. Reconnect with the persistent session
    redelivers it. Invalid payloads are ACKed and counted without logging content.

    Low-disk mode (#26): when ``free_bytes()`` falls below ``min_free_bytes``,
    environment and health events are ACKed **without being stored** and counted
    as ``shed``, so a nearly full card keeps recording detections instead of
    blocking every kind. It ends by itself when space comes back.
    """
    def __init__(self,path,capacity=1000,*,free_bytes=None,min_free_bytes=MIN_FREE_BYTES,
                 clock=time.monotonic):
        if capacity<1: raise ValueError('capacity must be positive')
        if min_free_bytes<0: raise ValueError('min_free_bytes must not be negative')
        self.path=path
        self.pending=queue.Queue(maxsize=capacity)
        self.stats=Counter()
        self.reconnect=threading.Event()
        self.free_bytes,self.min_free_bytes,self.clock=free_bytes,min_free_bytes,clock
        self.low_disk=False
        self._disk_checked_at=None

    def check_disk(self):
        """Update low-disk mode at most every DISK_CHECK_SECONDS; return it."""
        if self.free_bytes is None: return False
        now=self.clock()
        if self._disk_checked_at is not None and now-self._disk_checked_at<DISK_CHECK_SECONDS:
            return self.low_disk
        self._disk_checked_at=now
        try: free=self.free_bytes()
        except OSError:
            LOG.warning('free space could not be measured; low-disk mode unchanged')
            return self.low_disk
        low=free<self.min_free_bytes
        if low!=self.low_disk:
            if low: LOG.error('low disk space: %d bytes free; environment and health are not stored',free)
            else: LOG.info('disk space recovered: %d bytes free',free)
        self.low_disk=low
        return low

    def receive(self,client,userdata,msg):
        try:
            kind,event=decode(msg.topic,msg.payload)
        except MessagingError:
            self.stats['invalid']+=1
            LOG.warning('invalid event rejected bytes=%d',len(msg.payload))
            client.ack(msg.mid,msg.qos)
            return
        try:
            self.pending.put_nowait((kind,event,msg.mid,msg.qos))
        except queue.Full:
            self.stats['queue_full']+=1
            self.reconnect.set()

    def work(self,client,stop):
        store=Store(self.path)
        maintenance_at=time.monotonic()+60
        try:
            while not stop.is_set():
                if time.monotonic()>=maintenance_at:
                    try: store.maintain()
                    except Exception: LOG.warning("retention maintenance deferred")
                    # Keep the daily projection the dashboards read up to date.
                    try: self.stats['projected_days']+=len(store.refresh_projections())
                    except Exception: LOG.warning("daily projection refresh deferred")
                    maintenance_at=time.monotonic()+60
                try: item=self.pending.get(timeout=.2)
                except queue.Empty: continue
                kind,event,mid,qos=item
                if kind in SHED_WHEN_LOW_DISK and self.check_disk():
                    self.stats['shed']+=1
                    client.ack(mid,qos)
                    self.pending.task_done()
                    continue
                delay=1
                while not stop.is_set():
                    try:
                        inserted=store.insert(kind,event)
                    except ValueError:
                        self.stats['conflicting_id']+=1
                        LOG.error('conflicting event identity rejected')
                        client.ack(mid,qos)
                        break
                    except Exception:
                        # Keep only the current metadata item plus the bounded queue.
                        self.stats['storage_errors']+=1
                        LOG.warning('storage unavailable; event remains unacknowledged')
                        stop.wait(delay); delay=min(60,delay*2)
                        continue
                    self.stats['inserted' if inserted else 'duplicates']+=1
                    client.ack(mid,qos)
                    break
                self.pending.task_done()
        finally:
            store.close()


def main():
    import paho.mqtt.client as mqtt
    logging.basicConfig(level=logging.INFO)
    settings=MqttSettings.from_env(service='ingest')
    database=os.environ.get('TXORI_DATABASE','/var/lib/txori-kantua/events.sqlite')
    data_dir=os.path.dirname(os.path.abspath(database))
    consumer=Ingestor(database,free_bytes=lambda:shutil.disk_usage(data_dir).free,
                      min_free_bytes=int(os.environ.get('TXORI_MIN_FREE_BYTES',MIN_FREE_BYTES)))
    stop=threading.Event()
    for sig in (signal.SIGINT,signal.SIGTERM): signal.signal(sig,lambda *_:stop.set())
    client=mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
        client_id=f'txori-{settings.station_id}-ingest',clean_session=False,manual_ack=True)
    client.username_pw_set(settings.username,settings.password)
    topic=availability_topic(settings.station_id,'ingest')
    def state(status):
        return encode('availability',availability(station_id=settings.station_id,service='ingest',status=status))
    client.will_set(topic,state('offline'),qos=1,retain=True)
    client.reconnect_delay_set(1,60)
    def connected(c,u,f,reason,p):
        if not reason.is_failure:
            c.subscribe(f'txori/v1/{settings.station_id}/#',qos=1)
            c.publish(topic,state('online'),qos=1,retain=True)
    client.on_connect=connected
    client.on_message=consumer.receive
    worker=threading.Thread(target=consumer.work,args=(client,stop),daemon=True)
    worker.start()
    client.connect_async(settings.host,settings.port,settings.keepalive)
    client.loop_start()
    try:
        while not stop.wait(1):
            if not worker.is_alive():
                raise RuntimeError('ingest worker stopped')
            if consumer.reconnect.is_set():
                # Wait for room, then replay unacknowledged messages from broker.
                if consumer.pending.qsize()<consumer.pending.maxsize//2+1:
                    client.disconnect(); client.loop_stop()
                    client.connect_async(settings.host,settings.port,settings.keepalive)
                    client.loop_start(); consumer.reconnect.clear()
    finally:
        stop.set(); worker.join(timeout=5)
        if client.is_connected():
            client.publish(topic,state('offline'),qos=1,retain=True).wait_for_publish(2)
        client.disconnect(); client.loop_stop()


if __name__=='__main__': main()
