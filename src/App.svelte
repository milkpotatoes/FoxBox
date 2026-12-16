<script lang="ts">
  import AppHeader from "./lib/components/AppHeader.svelte";
  import DevicePanel from "./lib/components/DevicePanel.svelte";
  import CenterPanel from "./lib/components/CenterPanel.svelte";
  import BottomPanel from "./lib/components/BottomPanel.svelte";
  import TaskPanel from "./lib/components/TaskPanel.svelte";
  import Toast from "./lib/components/Toast.svelte";
  import StatusBar from "./lib/components/StatusBar.svelte";
  import SettingsDialog from "./lib/components/SettingsDialog.svelte";
</script>

<div class="app-layout">
  <AppHeader />
  <DevicePanel />
  <CenterPanel />
  <TaskPanel />
  <BottomPanel />
  <StatusBar />
</div>

<Toast />
<SettingsDialog />
