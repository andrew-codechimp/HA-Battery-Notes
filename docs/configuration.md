# Configuration

Global configuration settings can be changed by selecting the configuration cog on the main Battery Notes service.

| <div style="width:200px">Name</div> | Description                                                                                                                                                                                                                                                                                                                                                              |
| ----------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Show all devices                    | Will show all devices in the manual add dropdown, rather than just those with batteries.                                                                                                                                                                                                                                                                                 |
| Hide battery                        | Hide the standard battery when adding Battery+. This will not effect existing dashboards, automations etc.                                                                                                                                                                                                                                                               |
| Round battery                       | Round battery+ to whole percentages.                                                                                                                                                                                                                                                                                                                                     |
| Default battery low threshold       | The fallback threshold when a note has no non-zero individual or assigned group threshold. A library-matched model can provide an initial per-note value. |
| Default battery increase threshold  | The default threshold where the battery_notes_battery_increased event is fired, use this event for battery replaced automations. The threshold is the difference in increase between previous and current battery level. Can be overridden per group or device in configuration.                                                                                            |
| Auto discovery                      | Will automatically match devices against the library and create a setup flow within the integrations page, this occurs at instegration startup and repeats every 24 hours.                                                                                                                                                                                               |
| Enable battery replaced             | New battery notes will have a battery replaced sensor and butoon. If disabled new devices added to battery notes will have the battery replaced sensor and button disabled. Any battery notes you have previously added you will have to disable/re-enable these sensors manually, which also means you can enable specific sensors of important ones you want to track. |
| Hide battery low                    | Hide the battery low binary sensor when a battery percentage is available, avoiding duplication on generated dashboards.                                                                                                                                                                                                                                                 |
| User library                        | If specified then a user library file will be searched prior to the main library, the user library must be in the same format as the library and placed in the same folder (config/.storage/battery_notes). Only really used for dev purposes.                                                                                                                           |

## Battery threshold groups and bulk updates

The Battery Notes integration options also provide **Manage threshold groups**
and **Bulk update battery thresholds**:

- Create a named group with low-battery and battery-increase thresholds, then
  assign it to battery notes when adding or reconfiguring them. Selecting a
  saved group in its management form displays its current values for editing.
  An increase threshold of `0` uses the integration-wide default.
- A non-zero threshold saved on an individual note overrides its group's value.
  Set the individual low or increase threshold to `0` to use the group value;
  with no group value, `0` uses the corresponding global default.
- Bulk updates apply an individual threshold and/or group assignment to the
  chosen notes. Leave the threshold empty to preserve individual values; enter
  `0` to remove those overrides. Unselected notes are unchanged.
- Deleting a group removes that group assignment from its notes. Any individual
  threshold on those notes remains unchanged.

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
