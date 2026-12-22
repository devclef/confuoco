from datetime import datetime
import os
import influxdb_client
import pytz
from influxdb_client.client.write_api import SYNCHRONOUS

from energy_automation import logger

log = logger.setup_logger(__name__)
log.level = logger.logging.ERROR

# set url depending on if --remote-influxdb is passed
def set_url():
    if os.environ.get('REMOTE_INFLUXDB', None):
        log.info("Using remote influxdb")
        url = "http://localhost:8086"
    else:
        log.info("Using local influxdb")
        url = "influxdb.influxdb.svc.cluster.local:8086"
    log.debug("Influxdb url: %s", url)
    return url

def query_influxdb(bucket, query, params=None):
    org = os.environ['INFLUX_ORG']
    token = os.environ['INFLUX_TOKEN']
    url = set_url()
    client = influxdb_client.InfluxDBClient(url=url, token=token, org=org)
    query_api = client.query_api()

    log.debug(f"Querying influxdb: bucket: {bucket}, query: {query}")

    result = query_api.query(query=query, org=org, params=params)

    return result


def update_influxdb(bucket, measurement, tag_k, tag_v, field_k, field_v, ts=datetime.utcnow().
                    replace(microsecond=0, second=0, minute=0).replace(tzinfo=pytz.timezone('UTC'))):
    skip_db = os.environ.get('SKIP_DB', None)
    log.debug("SKIP_DB: %s", skip_db)
    if skip_db:
        # debug skipping db due to variable set true
        log.debug("Skip DB Update")
        return True
    org = os.environ['INFLUX_ORG']
    token = os.environ['INFLUX_TOKEN']
    url = set_url()
    # Store the URL of your InfluxDB instance
    #    print(ts,price)
    client = influxdb_client.InfluxDBClient(
        url=url,
        token=token,
        org=org
    )
    write_api = client.write_api(write_options=SYNCHRONOUS)
    log.debug("Writing to influxdb")
    # debug log all values including time to be written
    log.debug("measurement: %s, tag_k: %s, tag_v: %s, field_k: %s, field_v: %s, ts: %s", measurement, tag_k, tag_v,
              field_k, field_v, ts)

    p = influxdb_client.Point(measurement).tag(tag_k, tag_v).field(field_k, field_v).time(ts)
    write_api.write(bucket=bucket, org=org, record=p)
