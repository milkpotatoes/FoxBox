<script lang="ts">
  let {
    name,
    size = 20,
    filled = false,
    class: className = "",
  }: {
    name: string;
    size?: number;
    filled?: boolean;
    class?: string;
  } = $props();
</script>

<span
  class="material-symbols-outlined {className}"
  style="font-size: {size}px; font-variation-settings: 'FILL' {(filled ? 1 : 0)}, 'wght' 400, 'GRAD' 0, 'opsz' {size};"
>
  {name}
</span>
