import yaml
from energy_automation import logger
import os

log = logger.setup_logger(__name__)
config = None


def load_config():
    global config
    external_config_path = "energy_automation/conf/config.yaml"
    default_config_path = "energy_automation/conf/default_config.yaml"

    # Check if external config exists, if not, use the default
    if os.path.exists(external_config_path):
        log.debug("Using external config")
        config_path = external_config_path
    else:
        log.debug("Using default config")
        config_path = default_config_path

    log.info("Loading config from %s", config_path)
    with open(config_path, "r") as f:
        config = yaml.safe_load(f)
        log.debug("Config: %s", config)

#def load_config():
#    global config
#    log.info("Loading config")
#    with open("energy_automation/conf/config.yaml", "r") as f:
#        config = yaml.safe_load(f)
#        log.debug("Config: %s", config)
