@minLength(1)
param location string

@minLength(1)
param namePrefix string
param adminUsername string

@secure()
param adminPublicKey string

@description('Controller public IP or CIDR permitted to connect over SSH.')
@minLength(1)
param sshSource string

param serverSize string
param clientSize string = serverSize

@allowed([
  'rdma'
  'dpdk'
  'combined'
])
param profile string = 'rdma'

var sizes = [serverSize, clientSize]
var dualNic = profile != 'rdma'
var subnets = dualNic ? ['subnet', 'data'] : ['subnet']

resource nsg 'Microsoft.Network/networkSecurityGroups@2024-05-01' = {
  name: '${namePrefix}-nsg'
  location: location
  properties: {
    securityRules: [
      {
        name: 'AllowSSHInbound'
        properties: {
          priority: 1000
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '22'
          sourceAddressPrefix: sshSource
          destinationAddressPrefix: '*'
        }
      }
    ]
  }
}

resource vnet 'Microsoft.Network/virtualNetworks@2024-05-01' = {
  name: '${namePrefix}-vnet'
  location: location
  properties: {
    addressSpace: {
      addressPrefixes: [
        '10.0.0.0/16'
      ]
    }
    subnets: [for (name, i) in subnets: {
      name: '${namePrefix}-${name}'
      properties: {
        addressPrefix: '10.0.${i + 1}.0/24'
        networkSecurityGroup: {
          id: nsg.id
        }
      }
    }]
  }
}

resource publicIps 'Microsoft.Network/publicIPAddresses@2024-05-01' = [for (size, i) in sizes: {
  name: '${namePrefix}-pip-${i}'
  location: location
  sku: {
    name: 'Standard'
  }
  properties: {
    publicIPAllocationMethod: 'Static'
  }
}]

// The original single-NIC profile shares the primary NIC with Guest RDMA.
resource nics 'Microsoft.Network/networkInterfaces@2026-07-01' = [for (size, i) in sizes: {
  name: '${namePrefix}-nic-${i}'
  location: location
  properties: {
    enableAcceleratedNetworking: true
    enableGuestRdma: !dualNic
    ipConfigurations: [
      {
        name: 'ipconfig1'
        properties: {
          subnet: {
            id: '${vnet.id}/subnets/${namePrefix}-subnet'
          }
          privateIPAllocationMethod: 'Dynamic'
          publicIPAddress: {
            id: publicIps[i].id
          }
        }
      }
    ]
  }
}]

resource dataNics 'Microsoft.Network/networkInterfaces@2026-07-01' = [for (size, i) in sizes: if (dualNic) {
  name: '${namePrefix}-data-nic-${i}'
  location: location
  properties: {
    enableAcceleratedNetworking: true
    enableGuestRdma: profile == 'combined'
    ipConfigurations: [
      {
        name: 'ipconfig1'
        properties: {
          subnet: {
            id: '${vnet.id}/subnets/${namePrefix}-data'
          }
          privateIPAllocationMethod: 'Dynamic'
        }
      }
    ]
  }
}]

resource vms 'Microsoft.Compute/virtualMachines@2024-07-01' = [for (size, i) in sizes: {
  name: '${namePrefix}-vm-${i}'
  location: location
  properties: {
    hardwareProfile: {
      vmSize: size
    }
    osProfile: {
      computerName: '${namePrefix}-vm-${i}'
      adminUsername: adminUsername
      linuxConfiguration: {
        disablePasswordAuthentication: true
        ssh: {
          publicKeys: [
            {
              path: '/home/${adminUsername}/.ssh/authorized_keys'
              keyData: adminPublicKey
            }
          ]
        }
      }
    }
    storageProfile: {
      imageReference: {
        publisher: 'Canonical'
        offer: 'ubuntu-26_04-lts'
        sku: 'server'
        version: 'latest'
      }
      osDisk: {
        createOption: 'FromImage'
        managedDisk: {
          storageAccountType: 'Premium_LRS'
        }
      }
    }
    networkProfile: {
      networkInterfaces: concat([
        {
          id: nics[i].id
          properties: {
            primary: true
          }
        }
      ], dualNic ? [
        {
          id: dataNics[i]!.id
          properties: {
            primary: false
          }
        }
      ] : [])
    }
  }
}]
