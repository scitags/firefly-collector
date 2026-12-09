#!/bin/env python3

####
# Name: CRIC metadata Collector
# Description:
#   This script generates a MMDB file that collects relevant CRIC metadata
#
# Output Files:
#   cric.mmdb :
#       File Format: MMDB
#       Key: IP Range institute
#       Value:
#           name: The name of the CRIC site (e.g. AGLT2)
#           latitude: The latitude of the site (e.g. 43.101)
#           longitude: The longitude of the site (e.g. -81.111)
#           country: A short name for the organization (e.g. United States)
#           net_site: The CRIC netroute the prefix belongs to (e.g. AGLT2_UM IPv6)
#           netsite: The CRIC netsite of that netroute (e.g. US-AGLT2 University of Michigan); the
#                    same for a netsite's IPv4 and IPv6 routes, so it can tell two parts of one
#                    site apart (AGLT2_UM / AGLT2_MSU)
#           tier: A list of types that apply to this organization (e.g. 2)

import time
import logging
import requests
import argparse
import os
from netaddr import IPNetwork, IPSet
import json
from json import dumps
# pip install -U git+https://github.com/VimT/MaxMind-DB-Writer-python
from mmdb_writer import MMDBWriter


# DEFAULT_CRIC_URL="https://atlas-cric.cern.ch/api/atlas/site/query/?json"
DEFAULT_CRIC_URL = "https://wlcg-cric.cern.ch/api/core/rcsite/query/list/?json"


class CRICMetadataCollector:

    def __init__(self):
        self.log = None
        self.collection = "cric_metadata"

    def _write_mmdb(self, args, writer):
        outfile = args.output_mmdb
        if outfile:
            writer.to_db_file(outfile)

    def _get_cric_json(self, url, ca=None):
        self.log.debug(f"Getting url {url}")
        if os.path.isfile(url):
            # a CRIC rcsite JSON file fetched beforehand
            with open(url) as f:
                return json.load(f)
        # ca: a CA bundle file or directory (e.g. /etc/grid-security/certificates); none: no check
        result = requests.get(url, verify=ca if ca else False)
        # just exit if there are exceptions for now
        result_json = None
        try:
            result.raise_for_status()
            result_json = result.json()
        except requests.exceptions.HTTPError as e:
            self.log.error("HTTP error {0}".format(e))
            return
        except requests.exceptions.RequestException as e:
            self.log.error("Request error {0}".format(e))
        except ConnectionError as e:
            self.log.error("Connection error {0}".format(e))
        except ValueError as e:
            self.log.error(
                "Invalid JSON returned. Make sure the URL is correct. {0}".format(e))
        except:
            self.log.error("Unhandled exception")

        return result_json

    def collect(self, args):
        url = args.cric_url or DEFAULT_CRIC_URL
        mmdb = MMDBWriter(ip_version=6, ipv4_compatible=True,
                          database_type="GeoLite2-City")
        # (prefix, record) for every CRIC prefix. The writer lets a later insert overwrite an earlier
        # overlapping one, so insert the widest prefixes first: the most specific route then wins,
        # whatever the order in CRIC (e.g. 195.113.219.0/26 of prague_cesnet_lcg2 inside
        # 195.113.219.0/25 of praguelcg2).
        entries = []

        if url:
            result_json = self._get_cric_json(url, getattr(args, 'cric_ca', None))
            if result_json:
                for result in result_json.values():
                    netsites = result.get('netroutes')
                    if not netsites:
                        continue
                    for netsite in netsites.keys():
                        cric_vals = {"cric": {}}
                        # this will create 'location' if it doesn't exist so we don't run into keyerror
                        cric_vals.setdefault("location", {})

                        # add all relevant metadata for the WLCG-CRIC sites that we care about
                        # add name
                        if result.get("name", None):
                            cric_vals["name"] = result["name"]
                        # add latitude
                        if result.get("latitude", None):
                            cric_vals["location"]["lat"] = result["latitude"]
                        # add longitude
                        if result.get("longitude", None):
                            cric_vals["location"]["lon"] = result["longitude"]
                        # add rc_country
                        if result.get("country", None):
                            cric_vals["country"] = result["country"]
                        # add net_site (the netroute) and the netsite it belongs to
                        cric_vals["net_site"] = netsite
                        if netsites[netsite].get("netsite"):
                            cric_vals["netsite"] = netsites[netsite]["netsite"]
                        # add asn
                        cric_vals["asn"] = netsites[netsite].get("asn", 0)
                        # add rc_tier_level
                        if result.get("rc_tier_level", None):
                            cric_vals["tier"] = result["rc_tier_level"]

                        # get individual site prefixes
                        ip_prefixes = []
                        for key, prefix_ids in netsites[netsite].get("networks", {}).items():
                            for prefix_id in prefix_ids:
                                ip_prefixes.append(prefix_id)

                        # add to map
                        self.log.debug(ip_prefixes)
                        self.log.debug(cric_vals)
                        # Logstash only understands city and asn dbs, so fake this data as city name and expand in logstash later
                        # Record format:
                        # {"city": {"names": { "en": "JSON_TEXT_GOES_HERE"}},"location": {"latitude": 0.0, "longitude": 0.0 }}
                        # We have to have location or it won't work, we can strip it out in logstash as well
                        record = {"city": {"names": {"en": dumps(cric_vals)}},
                                  "location": {"latitude": 0.0, "longitude": 0.0}}
                        for prefix in ip_prefixes:
                            try:
                                entries.append((IPNetwork(prefix), record))
                            except Exception as e:
                                self.log.warning(f"Skipping invalid prefix {prefix!r} of {netsite}: {e}")

        for prefix, record in sorted(entries, key=lambda e: (e[0].version, e[0].prefixlen)):
            mmdb.insert_network(IPSet([prefix]), record)

        # write to MMDB file
        self._write_mmdb(args, mmdb)

    def add_cmdline_args(self, parser):
        parser.add_argument('--output_mmdb', dest='output_mmdb', default=None,
                            type=str, help='As optional filepath where MMDB metadata will be stored')
        parser.add_argument('--cric_ca', dest='cric_ca', default=None,
                            type=str, help='CA bundle file or directory to verify the CRIC server (default: no check)')

    def check_cmdline_args(self, args):
        if not args.output_mmdb:
            args.output_mmdb = os.environ.get('CRIC_META_OUTPUT_MMDB', None)
        if not args.cric_ca:
            args.cric_ca = os.environ.get('CRIC_CA', None)

    def build_arg_parser(self):
        # Parse command-line args
        parser = argparse.ArgumentParser(
            description='CRIC metadata collector that gathers information an stores in cache for measurement ingest')
        parser.add_argument('--cric_url', dest='cric_url', default=None,
                            type=str, help='The base CRIC URL to query')
        parser.add_argument('--log-config', dest='log_config', default=None,
                            type=str, help='A logging configuration file to give to python logging')
        parser.add_argument('--verbose', dest='verbose',
                            action='store_true', help='Give more output')
        parser.add_argument('--periodic', dest='periodic', default=0, type=int,
                            help='Run this action periodically every number of seconds specified.')
        self.add_cmdline_args(parser)

        return parser

    def check_args(self, args):
        # check for environment variables
        if not args.cric_url:
            args.cric_url = os.environ.get('CRIC_URL', DEFAULT_CRIC_URL)
        if not args.log_config:
            args.log_config = os.environ.get('CRIC_META_LOG_CONFIG', None)
        if not args.verbose:
            args.verbose = os.environ.get('CRIC_META_VERBOSE', False)
        if not args.periodic:
            args.periodic = int(os.environ.get('CRIC_META_PERIODIC', 0))

        # subclass hook to add more checks
        self.check_cmdline_args(args)

        # Setup logging
        if args.log_config:
            logging.config.fileConfig(args.log_config)
            self.log = logging.getLogger()
        else:
            logging.basicConfig(
                format="time=%(asctime)s level=%(levelname)s %(message)s")
            self.log = logging.getLogger()
            if args.verbose:
                self.log.setLevel(logging.DEBUG)
            else:
                self.log.setLevel(logging.INFO)

    def run(self):
        parser = self.build_arg_parser()
        args = parser.parse_args()
        self.check_args(args)

        # Get down to business
        if args.periodic > 0:
            self.log.info("collection={0} msg=Started".format(self.collection))
        while True:
            self.log.info(
                "collection={0} msg=Collection started".format(self.collection))
            self.collect(args)
            self.log.info(
                "collection={0} msg=Collection complete".format(self.collection))
            # if periodic, sleep, otherwise we are done
            if args.periodic > 0:
                self.log.info("collection={0} msg=Sleeping for {1} seconds".format(
                    self.collection, args.periodic))
                time.sleep(args.periodic)
            else:
                break


# Main function
if __name__ == "__main__":
    CRICMetadataCollector().run()

