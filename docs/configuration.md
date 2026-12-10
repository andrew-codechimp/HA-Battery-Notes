# Configuration

Global configuration settings can be changed by selecting the configuration cog on the main Battery Notes service.

| <div style="width:200px">Name</div>     | Description                                                                                                                                                                                                                                                                   |
| --------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Show all devices                        | Will show all devices in the manual add dropdown, rather than just those with batteries.                                                                                                                                                                                      |
| Hide battery                            | Hide the standard battery when adding Battery+. This will not effect existing dashboards, automations etc.                                                                                                                                                                    |
| Round battery                           | Round battery+ to whole percentages.                                                                                                                                                                                                                                          |
| Default battery low threshold           | The default threshold where a devices battery_low entity is set to true and the battery_notes_battery_threshold event is fired, can be overriden per device in device configuration.                                                                                          |
| Default battery increase threshold      | The default threshold where the battery_notes_battery_increased event is fired, use this event for battery replaced automations. The threshold is the difference in increase between previous and current battery level. Can be overriden per device in device configuration. |
| Auto discovery                          | Will automatically match devices against the library and create a setup flow within the integrations page, this occurs at instegration startup and repeats every 24 hours.                                                                                                    |
| Enable Battery Replaced button          | Enable the Battery Replaced button by default for new battery notes. The 'set_battery_replaced' action is still available and the auto replace battery option will still work if enabled.                                                                                     |
| Enable Battery Last Replaced sensor     | Enable the Battery Last Replaced sensor by default for new battery notes. Battery+ and Battery Low always include `battery_last_replaced` as an attribute.                                                                                                                    |
| Enable Battery Type                     | Enable the Battery Type sensor by default for new battery notes. Battery type stays available as an attribute.                                                                                                                                                                |
| Apply enable settings to existing notes | On submit, apply the above enable settings to existing notes. Entities you disabled manually stay disabled. Turning a setting off can also disable entities you enabled manually.                                                                                             |
| Hide battery low                        | Hide the battery low binary sensor when a battery percentage is available, avoiding duplication on generated dashboards.                                                                                                                                                      |
| User library                            | If specified then a user library file will be searched prior to the main library, the user library must be in the same format as the library and placed in the same folder (config/.storage/battery_notes). Only really used for dev purposes.                                |

# Debug Logging

To analyse issues on your installation it might be helpful to enable debug logging.

You can enable debug logging by going to the Battery Notes integration page. You can use the button below.

[![Open your Home Assistant instance and show Battery Notes.](https://my.home-assistant.io/badges/integrations.svg)](https://my.home-assistant.io/redirect/integration/?domain=battery_notes)

Next click `Enable debug logging`

**Alternatively**

Add the following to configuration.yaml:

```
    logger:
      default: warning
      logs:
        custom_components.battery_notes: debug
```
